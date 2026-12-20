"""应用层自动拍卖运行宿主：在单个工作线程执行同步 RunSession，UI 只做非阻塞轮询。

本模块不依赖 Qt，也不执行任何游戏输入：``AutoRunWorker`` 负责运行生命周期、线程安全的
启动/停止仲裁、只读快照与事件的增量交付。真实眼睛/手与游戏的装配由 :class:`RunSessionFactory`
在 P7 注入（``start(..., assembly=BuiltRun.assembly)``）；未注入工厂时仍使用
:class:`UnavailableSessionFactory` 明确拒绝启动，避免测试/误用触发真实输入。

事件游标与终态语义（``poll()``）：

- 宿主在内部保存“已交付的最大 seq”游标（初值 0，每次新 run 重置）与最近一次读到的累计
  事件元组；``poll()`` 在条件锁内按 seq 升序交付所有 ``seq > 游标`` 且 ``run_id`` 匹配的
  本轮事件，并推进游标。因此同一事件在本轮只会被交付一次，重复或并发 poll 都不会重放；
  会话若乱序返回或混入其他 run 的事件，宿主会排序并过滤。
- 运行中 ``poll()`` 通过 ``session.snapshot()`` / ``session.events()`` 做只读读取，返回
  ``running=True``、``finished=False``、``outcome=None``；已经交付过的事件不会再出现。
- 会话 ``run()`` 返回或抛异常后，工作线程在 ``_publish_finished`` 中读取最终快照与事件，
  发布 ``finished=True``、``running=False``，并给出 ``outcome`` 或非空 ``error``。
  此后 ``poll()`` 不再访问 session：它从宿主保存的最终快照/累计事件中补齐尚未交付的事件，
  再往后的每次 poll 返回同一终态且 ``events=()``。终态之后 ``snapshot``/``outcome``/
  ``error``/``run_id`` 保持不变，直到下一次 ``start``。
- ``close()`` 只关闭启动入口并请求停止，不清空游标、最终快照、终态或未交付事件；关闭后
  仍可 ``poll()`` 取回最后事件与终态（同样只交付一次）。只有新 run 的 ``start`` 才会重置
  游标与终态。
"""

from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from nte_auction.common.log import get_logger
from nte_auction.domain.config import RunRequest
from nte_auction.domain.records import RunEvent, RunOutcome, RunSnapshot

from .assembly import ModelAssembly

_LOGGER: logging.Logger = get_logger("app.run_worker")

DEFAULT_POLL_INTERVAL_SECONDS: float = 0.1
DEFAULT_THREAD_NAME: str = "nte-auction-runner"
UNAVAILABLE_CORE_MESSAGE: str = "自动拍卖会话未装配，未向游戏发送任何输入"


@runtime_checkable
class RunSession(Protocol):
    """一次运行所需的同步会话；P2 的 ``AutomationEngine`` 公开方法直接满足本协议。

    线程与并发契约：

    - ``run()`` 由宿主在唯一的工作线程中调用并阻塞到运行结束，返回 ``RunOutcome``；
      ``run()`` 抛异常时由宿主记录为 ``error``。
    - **``snapshot()`` 与 ``events()`` 必须允许在 ``run()`` 正由另一线程执行时被只读调用**：
      两者都必须是非阻塞、线程安全、无副作用的纯读取，分别返回不可变 ``RunSnapshot`` 与
      ``tuple[RunEvent, ...]``，不得暴露会话内部的可变对象；``run()`` 结束后仍应可读取，
      以便宿主取回终态。两者不得回调宿主或阻塞等待 ``run()`` 返回。
    - ``request_stop()`` 必须线程安全：它只登记停止请求（可由 UI 线程在任意时刻调用），
      由 ``run()`` 在下一个安全检查点生效；不自动执行 ESC、不强制终止线程、不直接操作游戏。
    - ``events()`` 每次返回该 run 的累计事件（``seq`` 从 1 递增、带 ``run_id``）；宿主会
      按 ``seq`` 增量交付并忽略其他 run 的事件。
    """

    def run(self) -> RunOutcome: ...

    def snapshot(self) -> RunSnapshot: ...

    def events(self) -> tuple[RunEvent, ...]: ...

    def request_stop(self) -> None: ...


@runtime_checkable
class RunSessionFactory(Protocol):
    """按不可变请求与模型装配构造一条尚未开始的会话；由宿主在工作线程中调用。

    兼容 P6 单参数工厂：``assembly`` 缺省为 None 时宿主仍只传 ``request``；
    P7 真实工厂要求收到 ``ModelAssembly`` 并与 ``request.config.provenance``
    核对一致。工厂在工作线程中调用，不得触碰 Qt。
    """

    def __call__(
        self, request: RunRequest, assembly: ModelAssembly | None = None
    ) -> RunSession: ...


class RunNotAvailableError(RuntimeError):
    """尚未装配运行会话（测试/回退工厂），运行不可用。"""


class UnavailableSessionFactory:
    """回退会话工厂：明确拒绝启动，避免误以为已经接入真实运行。

    生产入口已在 P7 注入 ``RealRunSessionFactory``；本工厂只用于未接线测试/回退，
    只抛出 :class:`RunNotAvailableError`，不创建会话、不操作窗口、不发送输入。
    ``detail`` 可附加中文说明。
    """

    _detail: str

    def __init__(self, detail: str = "") -> None:
        if not isinstance(detail, str):
            raise TypeError(f"detail 必须是 str：{detail!r}")
        self._detail = detail.strip()

    @property
    def detail(self) -> str:
        """构造时附加的说明；未提供时为空串。"""
        return self._detail

    def __call__(
        self, request: RunRequest, assembly: ModelAssembly | None = None
    ) -> RunSession:
        """无论请求内容如何都明确拒绝：不创建会话，也不向游戏发送任何输入。"""
        del assembly
        message: str = UNAVAILABLE_CORE_MESSAGE
        if self._detail:
            message = f"{message}；{self._detail}"
        raise RunNotAvailableError(message)


@dataclass(frozen=True, slots=True)
class WorkerUpdate:
    """一次 :meth:`AutoRunWorker.poll` 的只读结果（字段全部不可变）。

    - ``run_id``：当前或最近一次运行的 ID；从未运行过时为 None。
    - ``snapshot``：最新可读的 ``RunSnapshot``；会话尚未创建或从未运行时为 None。
    - ``events``：自上一次 ``poll()`` 以来、按 ``seq`` 严格递增且不重复的新事件；
      新的 run 会重置事件游标，终态之后再次 ``poll()`` 返回空元组。
    - ``outcome``：仅当 ``run()`` 正常返回时非空（终态）；
    - ``error``：会话创建/执行失败时的中文错误说明，没有错误时为 None；
    - ``running``：工作线程仍在执行本轮运行；
    - ``finished``：本轮运行已发布终态（正常结束、失败或会话异常）；从未运行过时为 False。
    """

    run_id: str | None
    snapshot: RunSnapshot | None
    events: tuple[RunEvent, ...]
    outcome: RunOutcome | None
    error: str | None
    running: bool
    finished: bool

    def __post_init__(self) -> None:
        if self.run_id is not None and (
            not isinstance(self.run_id, str) or not self.run_id
        ):
            raise ValueError(f"WorkerUpdate.run_id 必须是非空 str 或 None：{self.run_id!r}")
        if self.snapshot is not None and not isinstance(self.snapshot, RunSnapshot):
            raise ValueError("WorkerUpdate.snapshot 必须是 RunSnapshot 或 None")
        if not isinstance(self.events, tuple):
            raise ValueError("WorkerUpdate.events 必须是 tuple")
        if not isinstance(self.running, bool) or not isinstance(self.finished, bool):
            raise ValueError("WorkerUpdate.running/finished 必须是 bool")
        if self.running and self.finished:
            raise ValueError("WorkerUpdate.running 与 finished 不能同时为 True")
        if self.outcome is not None and not isinstance(self.outcome, RunOutcome):
            raise ValueError("WorkerUpdate.outcome 必须是 RunOutcome 或 None")
        if self.error is not None and (
            not isinstance(self.error, str) or not self.error
        ):
            raise ValueError("WorkerUpdate.error 必须是非空 str 或 None")
        last_seq: int = 0
        for event in self.events:
            if not isinstance(event, RunEvent):
                raise ValueError("WorkerUpdate.events 元素必须是 RunEvent")
            if self.run_id is None or event.run_id != self.run_id:
                raise ValueError("WorkerUpdate.events 的 run_id 必须与 WorkerUpdate.run_id 一致")
            if event.seq <= last_seq:
                raise ValueError("WorkerUpdate.events 必须按 seq 严格递增且不重复")
            last_seq = event.seq
        if self.run_id is None and (
            self.snapshot is not None
            or self.events
            or self.outcome is not None
            or self.error is not None
            or self.running
            or self.finished
        ):
            raise ValueError("从未运行过时 WorkerUpdate 只能是空更新")


class AutoRunWorker:
    """单工作线程运行宿主：UI 线程只调用 start/request_stop/poll/wait/close。

    行为约定：

    - ``start`` 仅在「没有活动运行且尚未关闭」时接受请求，创建并启动一个 daemon 工作线程
      后立即返回 True；已有活动运行返回 False 且不替换原运行；关闭后一律返回 False。
      并发调用 ``start`` 只会有一次返回 True。
    - ``request_stop`` 只登记停止并转发 ``session.request_stop()``；不自动 ESC、不杀线程。
      若会话工厂尚未返回 session，停止请求会被记住，并在 session 创建后、``run()`` 之前转发。
    - ``poll`` 可从 UI 线程频繁调用：只做短暂加锁的只读状态读取，不等待运行结束、不 sleep；
      直接读取 session 的不可变快照与累计事件，按 ``seq`` 增量交付，每个事件只交付一次；
      新 run 重置事件游标。
    - ``wait`` / ``close`` 使用条件变量等待，不做忙轮询；等待超时不会强行终止工作线程。
    - 工作线程只调用会话工厂/会话与 :mod:`nte_auction.common.log` 日志，不触碰 Qt 或 UI。

    锁约定：内部只有一个条件锁。持锁时只做内存状态读写与调用会话的只读
    ``snapshot()`` / ``events()``（协议要求它们非阻塞、不回调宿主）；``request_stop()``
    的转发在锁外进行；等待条件变量时 ``Condition.wait`` 会原子释放锁。``start`` 在持锁时
    启动新线程并短暂 ``join`` 上一轮已发布终态的工作线程（后者此后不再获取该锁）；
    ``close`` 在锁外 ``join`` 工作线程。
    """

    _session_factory: RunSessionFactory
    _assembly: ModelAssembly | None
    _poll_interval_seconds: float
    _thread_name: str
    _lock: threading.Lock
    _condition: threading.Condition
    _thread: threading.Thread | None
    _session: RunSession | None
    _run_id: str | None
    _generation: int
    _running: bool
    _finished: bool
    _closed: bool
    _stop_requested: bool
    _outcome: RunOutcome | None
    _error: str | None
    _final_snapshot: RunSnapshot | None
    _last_snapshot: RunSnapshot | None
    _observed_events: tuple[RunEvent, ...]
    _delivered_seq: int

    def __init__(
        self,
        session_factory: RunSessionFactory | None = None,
        *,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
        thread_name: str = DEFAULT_THREAD_NAME,
    ) -> None:
        """创建宿主；``session_factory`` 省略或为 None 时使用 ``UnavailableSessionFactory``。

        ``poll_interval_seconds`` 只做校验与保存，供 UI 调度 ``poll()`` 的定时器作参考；
        工作线程不会轮询、不会 sleep，它直接阻塞在 ``session.run()``。``thread_name`` 是
        工作线程名（便于日志/诊断）。参数非法抛 TypeError 或 ValueError。
        """
        resolved_factory: RunSessionFactory
        if session_factory is None:
            resolved_factory = UnavailableSessionFactory()
        elif callable(session_factory):
            resolved_factory = session_factory
        else:
            raise TypeError("session_factory 必须是可调用的 RunSessionFactory 或 None")
        interval: float = _validate_poll_interval(poll_interval_seconds)
        name: str = _validate_thread_name(thread_name)
        self._session_factory = resolved_factory
        self._assembly = None
        self._poll_interval_seconds = interval
        self._thread_name = name
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._thread = None
        self._session = None
        self._run_id = None
        self._generation = 0
        self._running = False
        self._finished = False
        self._closed = False
        self._stop_requested = False
        self._outcome = None
        self._error = None
        self._final_snapshot = None
        self._last_snapshot = None
        self._observed_events = ()
        self._delivered_seq = 0

    # ------------------------------------------------------------------ 只读属性
    @property
    def is_running(self) -> bool:
        """是否有活动运行（从 start 接受到终态发布为止，包含尚未创建 session 的启动阶段）。"""
        with self._condition:
            return self._running

    @property
    def is_closed(self) -> bool:
        """是否已调用 close；关闭后 start 一律返回 False。"""
        with self._condition:
            return self._closed

    @property
    def current_run_id(self) -> str | None:
        """当前或最近一次运行的 run_id；从未运行过时为 None。"""
        with self._condition:
            return self._run_id

    @property
    def poll_interval_seconds(self) -> float:
        """建议的 UI 轮询间隔（秒）；宿主自身不会 sleep。"""
        return self._poll_interval_seconds

    @property
    def thread_name(self) -> str:
        """工作线程名。"""
        return self._thread_name

    # ------------------------------------------------------------------ 生命周期
    def start(
        self, request: RunRequest, *, assembly: ModelAssembly | None = None
    ) -> bool:
        """在单个 daemon 工作线程中启动一次运行；立即返回，不等待运行结束。

        仅当没有活动运行且未关闭时接受请求并返回 True；已有活动运行（含正在创建 session
        的启动阶段）返回 False，不替换/不打断原运行；关闭后返回 False。``request`` 不合法
        抛 TypeError（且不改变任何状态）。``assembly`` 是 P7 ``BuiltRun.assembly``：
        提供时必须是 ``ModelAssembly`` 且 provenance 与 ``request.config.provenance``
        完全一致，否则抛 ValueError 且不改变状态；工作线程会把这两个参数一起交给
        会话工厂。线程安全：并发 start 只会有一次返回 True。
        """
        if not isinstance(request, RunRequest):
            raise TypeError(f"request 必须是 RunRequest：{type(request).__name__}")
        if assembly is not None:
            if not isinstance(assembly, ModelAssembly):
                raise TypeError(
                    f"assembly 必须是 ModelAssembly 或 None：{type(assembly).__name__}"
                )
            if (
                request.config.provenance is None
                or assembly.provenance != request.config.provenance
            ):
                raise ValueError(
                    "assembly 的模型快照/溯源必须与 RunRequest.config.provenance 完全一致"
                )
        with self._condition:
            if self._closed or self._running:
                return False
            previous: threading.Thread | None = self._thread
            if previous is not None and previous is not threading.current_thread():
                # 上一轮已发布终态（_running=False），其线程函数只剩返回；等它彻底退出，
                # 保证任意时刻至多存在一个本宿主的工作线程，也避免测试残留线程。
                previous.join()
            thread: threading.Thread = threading.Thread(
                target=self._worker_main,
                args=(request, assembly),
                name=self._thread_name,
                daemon=True,
            )
            # 持锁启动：新线程在 attach/finalize 前必须先取得本条件锁，因此它看到的一定是
            # 下面重置后的状态；若 start 失败，旧状态保持不变。
            thread.start()
            self._thread = thread
            self._generation += 1
            self._run_id = request.run_id
            self._assembly = assembly
            self._session = None
            self._running = True
            self._finished = False
            self._stop_requested = False
            self._outcome = None
            self._error = None
            self._final_snapshot = None
            self._last_snapshot = None
            self._observed_events = ()
            self._delivered_seq = 0
            return True

    def request_stop(self) -> bool:
        """请求停止活动运行；有活动运行返回 True，否则返回 False（线程安全、幂等）。

        只登记停止并转发 ``session.request_stop()``，不自动 ESC、不杀线程；停止由会话在
        下一个安全检查点生效。若会话工厂尚未返回 session（启动竞态），停止请求会被记住，
        并在 session 创建后、``run()`` 开始前立即转发。``session.request_stop()`` 自身抛
        异常时记录日志并仍返回 True（请求已登记，运行是否停下仍取决于会话的安全检查点）。
        """
        with self._condition:
            if not self._running:
                return False
            self._stop_requested = True
            session: RunSession | None = self._session
        if session is not None:
            self._forward_stop(session)
        return True

    def poll(self) -> WorkerUpdate:
        """非阻塞地取回当前/最近运行的只读快照与自上次 poll 以来的新事件。

        可从 UI 线程高频调用：不 sleep、不 join、不等待工作线程；持锁期间只做内存读写与
        调用会话的只读 ``snapshot()`` / ``events()``（协议要求两者非阻塞）。从未运行过时
        返回空更新；运行结束后继续返回 ``finished=True``、``running=False`` 的同一终态，
        且后续 poll 的 ``events`` 为空。每个事件按 ``seq`` 只交付一次；新 run 重置游标。
        """
        with self._condition:
            run_id: str | None = self._run_id
            if run_id is None:
                return _empty_update()
            if not self._running:
                events: tuple[RunEvent, ...] = self._drain_events_locked(run_id)
                return WorkerUpdate(
                    run_id=run_id,
                    snapshot=self._final_snapshot,
                    events=events,
                    outcome=self._outcome,
                    error=self._error,
                    running=False,
                    finished=self._finished,
                )
            session: RunSession | None = self._session
            if session is not None:
                self._refresh_from_session_locked(run_id, session)
            new_events: tuple[RunEvent, ...] = self._drain_events_locked(run_id)
            return WorkerUpdate(
                run_id=run_id,
                snapshot=self._last_snapshot,
                events=new_events,
                outcome=None,
                error=None,
                running=True,
                finished=False,
            )

    def wait(self, timeout: float = math.inf) -> bool:
        """等待调用时正在运行的那一轮结束；已空闲或等待成功返回 True，超时返回 False。

        从未运行过或已经结束立即返回 True。``timeout`` 默认 ``math.inf`` 表示无限等待；
        ``0`` 只做一次检查。不 sleep、不轮询、不消费事件游标；若等待期间另一个线程又启动了
        新 run，本方法只等待调用时目标的那一轮，不继续等待新 run。``timeout`` 接受 int 或
        float 秒数：负数、nan、-inf 抛 ValueError，bool 或非数值抛 TypeError；+inf 合法。
        """
        timeout_seconds: float = _validate_timeout(timeout)
        with self._condition:
            generation: int = self._generation
            if math.isinf(timeout_seconds):
                while self._running and self._generation == generation:
                    self._condition.wait()
                return True
            deadline: float = time.monotonic() + timeout_seconds
            while self._running and self._generation == generation:
                remaining: float = deadline - time.monotonic()
                if remaining <= 0.0:
                    return False
                self._condition.wait(remaining)
            return True

    def close(self, timeout: float = math.inf) -> None:
        """请求停止并等待工作线程退出；幂等；关闭后 ``start`` 一律返回 False。

        先登记关闭并转发停止请求（不自动 ESC、不杀线程），再 ``join`` 当前工作线程：
        ``timeout`` 默认 ``math.inf`` 表示无限等待；有限超时返回后线程可能仍在收尾（不抛异常、
        不终止线程），可再次 ``close()`` 或 ``wait()`` 等待。关闭不清空最近一次运行的状态与
        未消费事件，关闭后仍可 ``poll()`` 取回终态。在已结束/从未开始时调用也安全，重复调用
        幂等。若在工作线程内调用，只登记关闭与停止，不 ``join`` 自身。``timeout`` 接受 int
        或 float 秒数：负数、nan、-inf 抛 ValueError，bool 或非数值抛 TypeError（此时不改变
        关闭状态）；+inf 合法，表示无限等待。
        """
        timeout_seconds: float = _validate_timeout(timeout)
        with self._condition:
            self._closed = True
            was_running: bool = self._running
            if was_running:
                self._stop_requested = True
            thread: threading.Thread | None = self._thread
            session: RunSession | None = self._session if was_running else None
        if session is not None:
            self._forward_stop(session)
        if thread is None or thread is threading.current_thread():
            return
        if math.isinf(timeout_seconds):
            thread.join()
        else:
            thread.join(timeout_seconds)
        if thread.is_alive() and was_running:
            _LOGGER.warning(
                "close 等待运行工作线程超时（timeout=%r 秒）；线程仍在收尾，未强制终止，"
                "可再次 close()/wait()",
                timeout_seconds,
            )

    # ------------------------------------------------------------------ 工作线程
    def _worker_main(
        self, request: RunRequest, assembly: ModelAssembly | None
    ) -> None:
        """工作线程入口：执行会话、记录结果并发布终态；不触碰 Qt/UI。"""
        run_id: str = request.run_id
        outcome: RunOutcome | None = None
        error: str | None = None
        try:
            outcome, error = self._execute_session(request, assembly)
        except BaseException as exc:
            # KeyboardInterrupt/SystemExit 等不得被吞掉：记录后重新抛出，由线程 excepthook 处理；
            # 终态仍在 finally 中发布，避免宿主永久 running。
            error = f"运行工作线程被中断（{type(exc).__name__}）：{exc}"
            _LOGGER.exception("运行 %s 的工作线程被非 Exception 异常中断", run_id)
            raise
        finally:
            self._publish_finished(run_id=run_id, outcome=outcome, error=error)

    def _execute_session(
        self, request: RunRequest, assembly: ModelAssembly | None
    ) -> tuple[RunOutcome | None, str | None]:
        """创建会话并执行 run()；普通 Exception 一律转成中文 error，不向外抛出。"""
        run_id: str = request.run_id
        try:
            created: RunSession
            if assembly is None:
                created = self._session_factory(request)
            else:
                created = self._session_factory(request, assembly)
        except Exception as exc:
            _LOGGER.exception("运行 %s 创建运行会话失败", run_id)
            return None, f"创建运行会话失败（{type(exc).__name__}）：{exc}"
        if not isinstance(created, RunSession):
            message: str = (
                "会话工厂返回的对象未实现 RunSession 接口"
                f"（实际类型：{type(created).__name__}）"
            )
            _LOGGER.error("运行 %s：%s", run_id, message)
            return None, message
        session: RunSession = created
        pending_stop: bool = self._attach_session(session)
        if pending_stop:
            # 工厂创建期间用户已请求停止：在 run() 开始前立刻转发，避免丢失停止请求。
            self._forward_stop(session)
        try:
            raw_outcome: RunOutcome = session.run()
        except Exception as exc:
            _LOGGER.exception("运行 %s 的会话执行失败", run_id)
            return None, f"运行会话异常终止（{type(exc).__name__}）：{exc}"
        if not isinstance(raw_outcome, RunOutcome):
            message = (
                "会话 run() 未返回 RunOutcome"
                f"（实际类型：{type(raw_outcome).__name__}），运行结果未知"
            )
            _LOGGER.error("运行 %s：%s", run_id, message)
            return None, message
        return raw_outcome, None

    def _attach_session(self, session: RunSession) -> bool:
        """登记当前会话并返回此刻是否已有待转发的停止请求（与 request_stop 锁内竞态仲裁）。"""
        with self._condition:
            self._session = session
            return self._stop_requested

    def _forward_stop(self, session: RunSession) -> None:
        """把停止请求转发给会话；会话自身抛异常不影响宿主状态，只记日志。"""
        try:
            session.request_stop()
        except Exception:
            _LOGGER.exception("转发停止请求到运行会话失败；停止仍以会话的安全检查点为准")

    def _publish_finished(
        self,
        *,
        run_id: str,
        outcome: RunOutcome | None,
        error: str | None,
    ) -> None:
        """读取终态快照/事件并发布 finished；无论会话读取是否失败都必须让 running=False。"""
        final_snapshot: RunSnapshot | None = None
        final_events: tuple[RunEvent, ...] | None = None
        read_error: str | None = None
        with self._condition:
            session: RunSession | None = self._session
        if session is not None:
            try:
                snapshot_value: RunSnapshot = session.snapshot()
            except Exception as exc:
                _LOGGER.exception("运行 %s 结束时读取 snapshot() 失败", run_id)
                read_error = f"结束时读取快照失败（{type(exc).__name__}）：{exc}"
            else:
                if isinstance(snapshot_value, RunSnapshot):
                    final_snapshot = snapshot_value
                else:
                    read_error = "结束时 snapshot() 未返回 RunSnapshot"
                    _LOGGER.error("运行 %s：%s", run_id, read_error)
            try:
                events_value: tuple[RunEvent, ...] = session.events()
            except Exception as exc:
                _LOGGER.exception("运行 %s 结束时读取 events() 失败", run_id)
                if read_error is None:
                    read_error = f"结束时读取事件失败（{type(exc).__name__}）：{exc}"
            else:
                if isinstance(events_value, tuple) and all(
                    isinstance(event, RunEvent) for event in events_value
                ):
                    final_events = events_value
                else:
                    _LOGGER.error("运行 %s：结束时 events() 未返回 RunEvent 元组", run_id)
                    if read_error is None:
                        read_error = "结束时 events() 未返回 RunEvent 元组"
        resolved_error: str | None = error
        if resolved_error is None and outcome is None and read_error is not None:
            resolved_error = read_error
        with self._condition:
            if final_snapshot is not None:
                self._final_snapshot = final_snapshot
            else:
                self._final_snapshot = self._last_snapshot
            if final_events is not None:
                self._observed_events = final_events
            self._outcome = outcome
            self._error = resolved_error
            self._running = False
            self._finished = True
            self._condition.notify_all()

    # ------------------------------------------------------------------ 锁内辅助
    def _refresh_from_session_locked(self, run_id: str, session: RunSession) -> None:
        """在持锁时读取会话的只读快照/事件；读取失败只记日志并保留上次已知值。"""
        try:
            snapshot_value: RunSnapshot = session.snapshot()
        except Exception:
            _LOGGER.exception("运行 %s 轮询 snapshot() 失败；继续使用上次快照", run_id)
        else:
            if isinstance(snapshot_value, RunSnapshot):
                self._last_snapshot = snapshot_value
            else:
                _LOGGER.error("运行 %s：轮询 snapshot() 未返回 RunSnapshot", run_id)
        try:
            events_value: tuple[RunEvent, ...] = session.events()
        except Exception:
            _LOGGER.exception("运行 %s 轮询 events() 失败；继续使用上次事件", run_id)
        else:
            if isinstance(events_value, tuple) and all(
                isinstance(event, RunEvent) for event in events_value
            ):
                if len(events_value) >= len(self._observed_events):
                    self._observed_events = events_value
            else:
                _LOGGER.error("运行 %s：轮询 events() 未返回 RunEvent 元组", run_id)

    def _drain_events_locked(self, run_id: str) -> tuple[RunEvent, ...]:
        """交付 seq 大于游标的本 run 事件（排序、去重并推进游标）；调用方必须持有条件锁。"""
        last_seq: int = self._delivered_seq
        picked: list[RunEvent] = []
        ordered: list[RunEvent] = sorted(
            self._observed_events, key=lambda event: event.seq
        )
        for event in ordered:
            if event.run_id != run_id:
                continue
            if event.seq <= last_seq:
                continue
            picked.append(event)
            last_seq = event.seq
        self._delivered_seq = last_seq
        return tuple(picked)


def _empty_update() -> WorkerUpdate:
    """从未运行过时的空更新。"""
    return WorkerUpdate(
        run_id=None,
        snapshot=None,
        events=(),
        outcome=None,
        error=None,
        running=False,
        finished=False,
    )


def _validate_poll_interval(value: float) -> float:
    """校验轮询建议间隔为有限正数（bool 与字符串不接受）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"poll_interval_seconds 必须是有限正数：{value!r}")
    interval: float = float(value)
    if not math.isfinite(interval) or interval <= 0.0:
        raise ValueError(f"poll_interval_seconds 必须是有限正数：{value!r}")
    return interval


def _validate_thread_name(value: str) -> str:
    """校验线程名为非空白字符串。"""
    if not isinstance(value, str):
        raise TypeError(f"thread_name 必须是 str：{value!r}")
    if not value.strip():
        raise ValueError(f"thread_name 必须是非空 str：{value!r}")
    return value


def _validate_timeout(value: float) -> float:
    """校验超时为非负 float 秒数或 +inf（允许 int；bool/非数值 TypeError，负数/nan/-inf ValueError）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"timeout 必须是非负 float 或 +inf：{value!r}")
    seconds: float = float(value)
    if math.isnan(seconds) or seconds < 0.0:
        raise ValueError(f"timeout 必须是非负 float 或 +inf：{value!r}")
    return seconds
