"""P6 运行宿主测试：假 session/factory 验证线程、停止、轮询与终态语义，并含真实引擎集成。

全部使用假世界/假会话，不依赖 Qt、真实游戏或真实睡眠等待；仅用短超时防测试挂死。
"""

from __future__ import annotations

import dataclasses
import tempfile
import threading
import time
import unittest
import uuid
from collections.abc import Callable

from nte_auction.app.run_worker import (
    DEFAULT_POLL_INTERVAL_SECONDS,
    DEFAULT_THREAD_NAME,
    AutoRunWorker,
    RunNotAvailableError,
    RunSession,
    RunSessionFactory,
    UnavailableSessionFactory,
    WorkerUpdate,
)
from nte_auction.automation.action_ledger import JsonActionLedger
from nte_auction.automation.engine import AutomationEngine
from nte_auction.domain.config import RunConfig, RunRequest
from nte_auction.domain.enums import (
    EventKind,
    RunEndReason,
    RunStatus,
    SessionState,
)
from nte_auction.domain.records import RunEvent, RunOutcome, RunSnapshot
from nte_auction.models.valuation.contracts import (
    EstimationModelInput,
    EstimationModelOutput,
)
from tests.app_runtime_test_helpers import (
    FakeRunSession,
    SessionFactoryStub,
    make_event,
    make_request,
    require_error,
    require_outcome,
    require_snapshot,
    stop_aware_script,
    wait_until,
)
from tests.automation_test_helpers import (
    FakeAuctionWorld,
    make_config,
    make_engine,
    make_ledger,
)

LOGGER_NAME: str = "nte_auction.app.run_worker"


class SimulatedFatalSignal(BaseException):
    """测试用非 Exception 异常（与 KeyboardInterrupt/SystemExit 同属 BaseException）。"""


class _NoisyEventsSession(FakeRunSession):
    """events() 逆序返回累计事件并混入其他 run 的迟到事件，验证宿主排序与隔离。"""

    def events(self) -> tuple[RunEvent, ...]:
        own: tuple[RunEvent, ...] = super().events()
        foreign: RunEvent = make_event("run-from-previous-launch", 99, "上一轮迟到事件")
        return tuple(reversed(own)) + (foreign,)


class _PausingValuationWorld(FakeAuctionWorld):
    """在 estimate() 入口阻塞的假世界：把真实 AutomationEngine 确定性地暂停在工作线程内。"""

    pause_entered: threading.Event
    pause_release: threading.Event

    def __init__(self, config: RunConfig) -> None:
        super().__init__(config)
        self.pause_entered = threading.Event()
        self.pause_release = threading.Event()

    def estimate(self, model_input: EstimationModelInput) -> EstimationModelOutput:
        self.pause_entered.set()
        if not self.pause_release.wait(5.0):
            raise RuntimeError("集成测试等待放行 estimate 超时")
        return super().estimate(model_input)


class _WorkerTestCase(unittest.TestCase):
    """每个测试使用唯一线程名；登记 worker 清理（关闭并断言无残留运行线程）。"""

    thread_name: str

    def setUp(self) -> None:
        self.thread_name = f"nte-test-runner-{uuid.uuid4().hex[:12]}"

    def make_worker(
        self,
        factory: RunSessionFactory | None = None,
        *,
        poll_interval_seconds: float = 0.05,
    ) -> AutoRunWorker:
        worker: AutoRunWorker = AutoRunWorker(
            factory,
            poll_interval_seconds=poll_interval_seconds,
            thread_name=self.thread_name,
        )
        self.addCleanup(self._close_worker, worker)
        return worker

    def _close_worker(self, worker: AutoRunWorker) -> None:
        worker.close(timeout=3.0)
        leftover: list[threading.Thread] = [
            thread
            for thread in threading.enumerate()
            if thread.name == self.thread_name and thread.is_alive()
        ]
        self.assertEqual(leftover, [], "清理后仍有残留的运行工作线程")


class ConstructorAndValidationTest(_WorkerTestCase):
    def test_poll_before_any_run_returns_empty_update_and_stays_idle(self) -> None:
        factory: SessionFactoryStub = SessionFactoryStub()
        worker: AutoRunWorker = self.make_worker(factory)
        update: WorkerUpdate = worker.poll()
        self.assertEqual(
            update,
            WorkerUpdate(
                run_id=None,
                snapshot=None,
                events=(),
                outcome=None,
                error=None,
                running=False,
                finished=False,
            ),
        )
        self.assertFalse(update.running)
        self.assertFalse(update.finished)
        self.assertFalse(worker.is_running)
        self.assertFalse(worker.is_closed)
        self.assertIsNone(worker.current_run_id)
        self.assertTrue(worker.wait(0.0))
        self.assertFalse(worker.request_stop())
        self.assertEqual(factory.requests, [])
        self.assertEqual(worker.poll().events, ())

    def test_constructor_validates_factory_interval_and_thread_name(self) -> None:
        with self.assertRaises(TypeError):
            AutoRunWorker(42)
        with self.assertRaises(TypeError):
            AutoRunWorker("not-a-factory")
        for interval in (0.0, -0.1, float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                AutoRunWorker(poll_interval_seconds=interval)
        for bad_interval in (True, False, "0.1", None):
            with self.assertRaises(TypeError):
                AutoRunWorker(poll_interval_seconds=bad_interval)
        for blank_name in ("", "   ", "\t\n"):
            with self.assertRaises(ValueError):
                AutoRunWorker(thread_name=blank_name)
        with self.assertRaises(TypeError):
            AutoRunWorker(thread_name=123)
        worker: AutoRunWorker = AutoRunWorker(poll_interval_seconds=1)
        self.addCleanup(self._close_worker, worker)
        self.assertEqual(worker.poll_interval_seconds, 1.0, "整数间隔可接受并保存为 float")
        self.assertEqual(worker.thread_name, DEFAULT_THREAD_NAME)
        default_worker: AutoRunWorker = AutoRunWorker()
        self.addCleanup(self._close_worker, default_worker)
        self.assertEqual(
            default_worker.poll_interval_seconds, DEFAULT_POLL_INTERVAL_SECONDS
        )
        self.assertEqual(default_worker.thread_name, DEFAULT_THREAD_NAME)

    def test_start_and_timeout_arguments_are_validated(self) -> None:
        factory: SessionFactoryStub = SessionFactoryStub()
        worker: AutoRunWorker = self.make_worker(factory)
        with self.assertRaises(TypeError):
            worker.start("not-a-request")
        with self.assertRaises(TypeError):
            worker.start(None)
        self.assertEqual(factory.requests, [])
        self.assertIsNone(worker.poll().run_id)
        for bad_timeout in (-0.01, float("nan"), float("-inf")):
            with self.assertRaises(ValueError):
                worker.wait(bad_timeout)
            with self.assertRaises(ValueError):
                worker.close(bad_timeout)
        for bad_type in (True, "1"):
            with self.assertRaises(TypeError):
                worker.wait(bad_type)
            with self.assertRaises(TypeError):
                worker.close(bad_type)
        self.assertFalse(worker.is_closed, "非法 timeout 的 close 不应改变关闭状态")
        # 默认、显式 +inf 都是合法 timeout：空闲时立即返回 True；0 只检查一次。
        self.assertTrue(worker.wait())
        self.assertTrue(worker.wait(float("inf")))
        self.assertTrue(worker.wait(0.0))
        self.assertTrue(worker.wait(timeout=0))
        worker.close(timeout=float("inf"))
        self.assertTrue(worker.is_closed)
        self.assertFalse(worker.is_running)

    def test_worker_update_contract_is_frozen_slotted_and_validated(self) -> None:
        worker: AutoRunWorker = self.make_worker()
        update: WorkerUpdate = worker.poll()
        field_names: tuple[str, ...] = tuple(
            field.name for field in dataclasses.fields(WorkerUpdate)
        )
        self.assertEqual(
            field_names,
            (
                "run_id",
                "snapshot",
                "events",
                "outcome",
                "error",
                "running",
                "finished",
            ),
        )
        self.assertFalse(hasattr(update, "__dict__"), "WorkerUpdate 必须使用 slots")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            update.running = True
        with self.assertRaises(ValueError):
            WorkerUpdate(
                run_id=None,
                snapshot=None,
                events=(),
                outcome=None,
                error=None,
                running=True,
                finished=True,
            )
        with self.assertRaises(ValueError):
            WorkerUpdate(
                run_id=None,
                snapshot=None,
                events=(),
                outcome=None,
                error=None,
                running=False,
                finished=True,
            )
        with self.assertRaises(ValueError):
            WorkerUpdate(
                run_id="run-x",
                snapshot=None,
                events=(make_event("other-run", 1, "外来事件"),),
                outcome=None,
                error=None,
                running=True,
                finished=False,
            )
        unordered: tuple[RunEvent, ...] = (
            make_event("run-x", 2, "二"),
            make_event("run-x", 1, "一"),
        )
        with self.assertRaises(ValueError):
            WorkerUpdate(
                run_id="run-x",
                snapshot=None,
                events=unordered,
                outcome=None,
                error=None,
                running=True,
                finished=False,
            )


class UnavailableFactoryTest(_WorkerTestCase):
    def test_default_factory_raises_run_not_available_with_explicit_message(self) -> None:
        factory: UnavailableSessionFactory = UnavailableSessionFactory()
        self.assertIsInstance(factory, RunSessionFactory)
        self.assertEqual(factory.detail, "")
        with self.assertRaises(RunNotAvailableError) as caught:
            factory(make_request("run-x"))
        self.assertIsInstance(caught.exception, RuntimeError)
        self.assertIn("自动拍卖会话未装配，未向游戏发送任何输入", str(caught.exception))

    def test_factory_detail_is_included_and_validated(self) -> None:
        factory: UnavailableSessionFactory = UnavailableSessionFactory(
            "真实眼睛/手与游戏联调将在 P7 接入"
        )
        self.assertEqual(factory.detail, "真实眼睛/手与游戏联调将在 P7 接入")
        with self.assertRaises(RunNotAvailableError) as caught:
            factory(make_request())
        message: str = str(caught.exception)
        self.assertIn("自动拍卖会话未装配，未向游戏发送任何输入", message)
        self.assertIn("真实眼睛/手与游戏联调将在 P7 接入", message)
        with self.assertRaises(TypeError):
            UnavailableSessionFactory(123)
        with self.assertRaises(RunNotAvailableError):
            factory("not-a-request")

    def test_default_worker_reports_unavailable_error_logs_traceback_and_allows_restart(
        self,
    ) -> None:
        worker: AutoRunWorker = self.make_worker()
        with self.assertLogs(LOGGER_NAME, level="ERROR") as captured:
            self.assertTrue(worker.start(make_request("run-a")))
            self.assertTrue(worker.wait(3.0))
            first: WorkerUpdate = worker.poll()
            self.assertTrue(worker.start(make_request("run-b")))
            self.assertTrue(worker.wait(3.0))
            second: WorkerUpdate = worker.poll()
        self.assertTrue(first.finished)
        self.assertFalse(first.running)
        self.assertEqual(first.run_id, "run-a")
        self.assertIsNone(first.snapshot)
        self.assertEqual(first.events, ())
        self.assertIsNone(first.outcome)
        self.assertIn("自动拍卖会话未装配，未向游戏发送任何输入", require_error(first))
        self.assertIn("RunNotAvailableError", require_error(first))
        self.assertTrue(second.finished)
        self.assertFalse(second.running)
        self.assertEqual(second.run_id, "run-b")
        self.assertEqual(second.events, ())
        self.assertIn("自动拍卖会话未装配，未向游戏发送任何输入", require_error(second))
        log_text: str = "\n".join(captured.output)
        self.assertIn("Traceback", log_text)
        self.assertIn("自动拍卖会话未装配，未向游戏发送任何输入", log_text)
        self.assertIn("RunNotAvailableError", log_text)


class StartAndThreadTest(_WorkerTestCase):
    def test_start_returns_immediately_and_runs_on_daemon_worker_thread(self) -> None:
        release: threading.Event = threading.Event()
        sessions: list[FakeRunSession] = []

        def script(session: FakeRunSession) -> RunOutcome:
            session.emit("运行中")
            if not release.wait(5.0):
                return session.finish(
                    RunStatus.FAILED, RunEndReason.INTERNAL_ERROR, "测试放行超时"
                )
            session.emit("结束")
            return session.finish(
                RunStatus.COMPLETED,
                RunEndReason.MAX_GAMES_REACHED,
                "假运行完成",
                saved_games=1,
            )

        def builder(request: RunRequest) -> RunSession:
            session: FakeRunSession = FakeRunSession(request.run_id, script)
            sessions.append(session)
            return session

        factory: SessionFactoryStub = SessionFactoryStub(builder)
        worker: AutoRunWorker = self.make_worker(factory)
        self.addCleanup(release.set)
        main_thread_id: int = threading.get_ident()
        started_at: float = time.monotonic()
        accepted: bool = worker.start(make_request("run-thread"))
        elapsed: float = time.monotonic() - started_at
        self.assertTrue(accepted)
        self.assertLess(elapsed, 0.5, "start 不应等待 session.run()")
        self.assertTrue(worker.is_running)
        self.assertEqual(worker.current_run_id, "run-thread")
        self.assertTrue(wait_until(lambda: len(sessions) == 1))
        session: FakeRunSession = sessions[0]
        self.assertTrue(session.run_started.wait(2.0))
        self.assertNotEqual(session.thread_id, main_thread_id)
        self.assertEqual(factory.call_thread_ids, [session.thread_id])
        threads: list[threading.Thread] = [
            thread
            for thread in threading.enumerate()
            if thread.name == self.thread_name
        ]
        self.assertEqual(len(threads), 1)
        self.assertTrue(threads[0].daemon, "工作线程必须是 daemon")
        self.assertEqual(threads[0].name, self.thread_name)
        self.assertNotEqual(threads[0].ident, main_thread_id)
        self.assertTrue(wait_until(lambda: len(session.events()) >= 1))
        # 阻塞在 session.run() 时 poll 仍立即返回，并给出运行中状态与已发事件。
        poll_started: float = time.monotonic()
        update: WorkerUpdate = worker.poll()
        self.assertLess(time.monotonic() - poll_started, 0.5)
        self.assertTrue(update.running)
        self.assertFalse(update.finished)
        self.assertEqual(update.run_id, "run-thread")
        self.assertIsNone(update.outcome)
        self.assertIsNone(update.error)
        self.assertEqual([event.message for event in update.events], ["运行中"])
        self.assertEqual(require_snapshot(update).event_seq, 1)
        release.set()
        self.assertTrue(worker.wait(3.0))
        self.assertFalse(worker.is_running)
        final: WorkerUpdate = worker.poll()
        self.assertTrue(final.finished)
        self.assertFalse(final.running)
        outcome: RunOutcome = require_outcome(final)
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(outcome.saved_games, 1)
        self.assertEqual([event.seq for event in final.events], [2, 3])
        self.assertTrue(wait_until(lambda: not threads[0].is_alive()))
        self.assertEqual(
            [
                thread
                for thread in threading.enumerate()
                if thread.name == self.thread_name and thread.is_alive()
            ],
            [],
        )

    def test_duplicate_start_is_rejected_without_replacing_active_run(self) -> None:
        release: threading.Event = threading.Event()
        sessions: list[FakeRunSession] = []

        def script(session: FakeRunSession) -> RunOutcome:
            session.emit("运行中")
            if not release.wait(5.0):
                return session.finish(
                    RunStatus.FAILED, RunEndReason.INTERNAL_ERROR, "测试放行超时"
                )
            session.emit("结束")
            return session.finish(
                RunStatus.COMPLETED,
                RunEndReason.MAX_GAMES_REACHED,
                f"{session.run_id} 完成",
                saved_games=1,
            )

        def builder(request: RunRequest) -> RunSession:
            session: FakeRunSession = FakeRunSession(request.run_id, script)
            sessions.append(session)
            return session

        factory: SessionFactoryStub = SessionFactoryStub(builder)
        worker: AutoRunWorker = self.make_worker(factory)
        self.addCleanup(release.set)
        self.assertTrue(worker.start(make_request("run-first")))
        self.assertTrue(wait_until(lambda: len(sessions) == 1))
        self.assertTrue(sessions[0].run_started.wait(2.0))
        # 活动运行期间重复 start：拒绝、不创建新会话、不替换活动 run。
        self.assertFalse(worker.start(make_request("run-second")))
        self.assertEqual(len(factory.requests), 1)
        self.assertEqual(factory.requests[0].run_id, "run-first")
        self.assertEqual(len(sessions), 1)
        self.assertEqual(worker.current_run_id, "run-first")
        self.assertTrue(worker.is_running)
        with self.assertRaises(TypeError):
            worker.start("bad-request")
        self.assertTrue(worker.is_running)
        self.assertEqual(worker.current_run_id, "run-first")
        release.set()
        self.assertTrue(worker.wait(3.0))
        first_final: WorkerUpdate = worker.poll()
        self.assertEqual(first_final.run_id, "run-first")
        self.assertEqual(require_outcome(first_final).message, "run-first 完成")
        self.assertEqual([event.seq for event in first_final.events], [1, 2, 3])
        # 完成后才允许开始新的 run。
        self.assertTrue(worker.start(make_request("run-second")))
        self.assertTrue(worker.wait(3.0))
        second_final: WorkerUpdate = worker.poll()
        self.assertEqual(second_final.run_id, "run-second")
        self.assertEqual(require_outcome(second_final).message, "run-second 完成")
        self.assertEqual([event.seq for event in second_final.events], [1, 2, 3])
        self.assertEqual(len(sessions), 2)
        self.assertEqual(worker.current_run_id, "run-second")

    def test_wait_times_out_while_running_then_returns_true_on_finish(self) -> None:
        release: threading.Event = threading.Event()
        sessions: list[FakeRunSession] = []

        def script(session: FakeRunSession) -> RunOutcome:
            session.emit("运行中")
            if not release.wait(5.0):
                return session.finish(
                    RunStatus.FAILED, RunEndReason.INTERNAL_ERROR, "测试放行超时"
                )
            return session.finish(
                RunStatus.COMPLETED, RunEndReason.MAX_GAMES_REACHED, "完成"
            )

        def builder(request: RunRequest) -> RunSession:
            session: FakeRunSession = FakeRunSession(request.run_id, script)
            sessions.append(session)
            return session

        worker: AutoRunWorker = self.make_worker(SessionFactoryStub(builder))
        self.addCleanup(release.set)
        self.assertTrue(worker.wait(0.0), "从未运行过时 wait 立即返回 True")
        self.assertTrue(worker.start(make_request("run-wait")))
        self.assertTrue(wait_until(lambda: len(sessions) == 1))
        self.assertTrue(sessions[0].run_started.wait(2.0))
        self.assertFalse(worker.wait(0.02), "仍在运行且已超时应返回 False")
        self.assertTrue(worker.is_running)
        release.set()
        self.assertTrue(worker.wait(3.0))
        self.assertFalse(worker.is_running)
        self.assertTrue(worker.wait(0.0), "已结束的 wait 立即返回 True")
        self.assertTrue(worker.poll().finished)

    def test_wait_default_and_positive_infinity_block_until_finish(self) -> None:
        release: threading.Event = threading.Event()
        sessions: list[FakeRunSession] = []

        def script(session: FakeRunSession) -> RunOutcome:
            session.emit("运行中")
            if not release.wait(5.0):
                return session.finish(
                    RunStatus.FAILED, RunEndReason.INTERNAL_ERROR, "测试放行超时"
                )
            return session.finish(
                RunStatus.COMPLETED, RunEndReason.MAX_GAMES_REACHED, "完成"
            )

        def builder(request: RunRequest) -> RunSession:
            session: FakeRunSession = FakeRunSession(request.run_id, script)
            sessions.append(session)
            return session

        worker: AutoRunWorker = self.make_worker(SessionFactoryStub(builder))
        self.addCleanup(release.set)

        # 默认 timeout=math.inf：阻塞到本轮运行结束，不立即返回、不超时。
        results_default: list[bool] = []

        def wait_default() -> None:
            results_default.append(worker.wait())

        self.assertTrue(worker.start(make_request("run-wait-default")))
        self.assertTrue(wait_until(lambda: len(sessions) == 1))
        self.assertTrue(sessions[0].run_started.wait(2.0))
        self.assertTrue(wait_until(lambda: len(sessions[0].events()) >= 1))
        waiter_default: threading.Thread = threading.Thread(
            target=wait_default,
            name=f"{self.thread_name}-wait-default",
            daemon=True,
        )
        waiter_default.start()
        time.sleep(0.02)
        self.assertTrue(
            waiter_default.is_alive(), "wait() 默认应等待运行结束，而不能立即返回"
        )
        self.assertEqual(results_default, [])
        self.assertTrue(worker.is_running)
        release.set()
        waiter_default.join(3.0)
        self.assertFalse(waiter_default.is_alive())
        self.assertEqual(results_default, [True])
        self.assertFalse(worker.is_running)
        self.assertTrue(worker.poll().finished)
        self.assertTrue(worker.wait(), "已结束后 wait() 立即返回 True")

        # 显式 timeout=+inf：同样等满本轮运行直到结束。
        release.clear()
        results_inf: list[bool] = []

        def wait_inf() -> None:
            results_inf.append(worker.wait(float("inf")))

        self.assertTrue(worker.start(make_request("run-wait-inf")))
        self.assertTrue(wait_until(lambda: len(sessions) == 2))
        self.assertTrue(sessions[1].run_started.wait(2.0))
        self.assertTrue(wait_until(lambda: len(sessions[1].events()) >= 1))
        waiter_inf: threading.Thread = threading.Thread(
            target=wait_inf,
            name=f"{self.thread_name}-wait-inf",
            daemon=True,
        )
        waiter_inf.start()
        time.sleep(0.02)
        self.assertTrue(
            waiter_inf.is_alive(), "wait(+inf) 应等待运行结束，而不能立即返回"
        )
        self.assertEqual(results_inf, [])
        self.assertTrue(worker.is_running)
        release.set()
        waiter_inf.join(3.0)
        self.assertFalse(waiter_inf.is_alive())
        self.assertEqual(results_inf, [True])
        self.assertFalse(worker.is_running)
        self.assertTrue(worker.poll().finished)

    def test_concurrent_start_accepts_exactly_one_run(self) -> None:
        sessions: list[FakeRunSession] = []

        def builder(request: RunRequest) -> RunSession:
            session: FakeRunSession = FakeRunSession(request.run_id, stop_aware_script)
            sessions.append(session)
            return session

        factory: SessionFactoryStub = SessionFactoryStub(builder)
        worker: AutoRunWorker = self.make_worker(factory)
        racer_count: int = 8
        barrier: threading.Barrier = threading.Barrier(racer_count)
        results: list[bool] = []
        results_lock: threading.Lock = threading.Lock()

        def attempt_start() -> None:
            barrier.wait(timeout=3.0)
            accepted: bool = worker.start(make_request("run-concurrent"))
            with results_lock:
                results.append(accepted)

        racers: list[threading.Thread] = [
            threading.Thread(
                target=attempt_start,
                name=f"start-racer-{index}",
                daemon=True,
            )
            for index in range(racer_count)
        ]
        for racer in racers:
            racer.start()
        for racer in racers:
            racer.join(timeout=5.0)
        self.assertFalse(any(racer.is_alive() for racer in racers), "并发 start 线程未退出")
        self.assertEqual(len(results), racer_count)
        self.assertEqual(results.count(True), 1, "并发 start 只能有一次成功")
        self.assertEqual(len(factory.requests), 1)
        self.assertTrue(wait_until(lambda: len(sessions) == 1))
        session: FakeRunSession = sessions[0]
        self.assertTrue(session.run_started.wait(2.0))
        self.assertEqual(worker.current_run_id, "run-concurrent")
        self.assertTrue(worker.request_stop())
        self.assertTrue(worker.wait(3.0))
        final: WorkerUpdate = worker.poll()
        self.assertTrue(final.finished)
        self.assertFalse(final.running)
        self.assertEqual(require_outcome(final).status, RunStatus.STOPPED)
        self.assertEqual(len(factory.requests), 1)


class PollSemanticsTest(_WorkerTestCase):
    def test_poll_delivers_snapshot_and_new_events_exactly_once_in_seq_order(self) -> None:
        gate: threading.Event = threading.Event()
        sessions: list[FakeRunSession] = []

        def script(session: FakeRunSession) -> RunOutcome:
            session.emit("阶段一")
            session.emit("阶段二")
            if not gate.wait(5.0):
                return session.finish(
                    RunStatus.FAILED, RunEndReason.INTERNAL_ERROR, "等待放行超时"
                )
            session.emit("阶段三")
            session.emit("阶段四")
            return session.finish(
                RunStatus.COMPLETED,
                RunEndReason.MAX_GAMES_REACHED,
                "假运行完成",
                saved_games=2,
            )

        def builder(request: RunRequest) -> RunSession:
            session: FakeRunSession = FakeRunSession(request.run_id, script)
            sessions.append(session)
            return session

        worker: AutoRunWorker = self.make_worker(SessionFactoryStub(builder))
        self.addCleanup(gate.set)
        self.assertTrue(worker.start(make_request("run-poll")))
        self.assertTrue(wait_until(lambda: len(sessions) == 1))
        session: FakeRunSession = sessions[0]
        self.assertTrue(session.run_started.wait(2.0))
        self.assertTrue(wait_until(lambda: len(session.events()) >= 2))

        first: WorkerUpdate = worker.poll()
        self.assertTrue(first.running)
        self.assertFalse(first.finished)
        self.assertEqual(first.run_id, "run-poll")
        self.assertIsNone(first.outcome)
        self.assertIsNone(first.error)
        self.assertEqual([event.seq for event in first.events], [1, 2])
        self.assertEqual([event.message for event in first.events], ["阶段一", "阶段二"])
        self.assertEqual([event.run_id for event in first.events], ["run-poll", "run-poll"])
        first_snapshot: RunSnapshot = require_snapshot(first)
        self.assertEqual(first_snapshot.event_seq, 2)
        self.assertEqual(first_snapshot.message, "阶段二")
        self.assertEqual(first_snapshot.status, RunStatus.RUNNING)
        self.assertEqual(first_snapshot.session_state, SessionState.IN_GAME)

        # 没有新事件时再 poll：events 为空、快照保持最新，不重复旧事件。
        second: WorkerUpdate = worker.poll()
        self.assertTrue(second.running)
        self.assertFalse(second.finished)
        self.assertEqual(second.events, ())
        self.assertEqual(require_snapshot(second), first_snapshot)
        self.assertIsNone(second.outcome)
        self.assertIsNone(second.error)

        gate.set()
        self.assertTrue(worker.wait(3.0))
        third: WorkerUpdate = worker.poll()
        self.assertFalse(third.running)
        self.assertTrue(third.finished)
        self.assertEqual(third.run_id, "run-poll")
        self.assertEqual([event.seq for event in third.events], [3, 4, 5])
        self.assertEqual(
            [event.message for event in third.events],
            ["阶段三", "阶段四", "假运行完成"],
        )
        final_snapshot: RunSnapshot = require_snapshot(third)
        self.assertEqual(final_snapshot.event_seq, 5)
        self.assertEqual(final_snapshot.message, "假运行完成")
        self.assertEqual(final_snapshot.status, RunStatus.COMPLETED)
        self.assertEqual(final_snapshot.session_state, SessionState.COMPLETED)
        self.assertEqual(final_snapshot.saved_games, 2)
        self.assertEqual(final_snapshot.end_reason, RunEndReason.MAX_GAMES_REACHED)
        outcome: RunOutcome = require_outcome(third)
        self.assertEqual(outcome.run_id, "run-poll")
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(outcome.reason, RunEndReason.MAX_GAMES_REACHED)
        self.assertEqual(outcome.message, "假运行完成")
        self.assertEqual(outcome.saved_games, 2)
        self.assertIsNone(third.error)

        # 终态后的后续 poll：不再重复旧事件，终态信息保持不变。
        fourth: WorkerUpdate = worker.poll()
        self.assertEqual(fourth.events, ())
        self.assertTrue(fourth.finished)
        self.assertFalse(fourth.running)
        self.assertEqual(fourth.outcome, outcome)
        self.assertEqual(fourth.snapshot, final_snapshot)
        self.assertIsNone(fourth.error)
        delivered: tuple[RunEvent, ...] = (
            first.events + second.events + third.events + fourth.events
        )
        self.assertEqual([event.seq for event in delivered], [1, 2, 3, 4, 5])
        self.assertEqual(len({event.seq for event in delivered}), 5)

    def test_poll_sorts_by_seq_and_ignores_events_of_other_runs(self) -> None:
        def builder(request: RunRequest) -> RunSession:
            return _NoisyEventsSession(request.run_id)

        worker: AutoRunWorker = self.make_worker(SessionFactoryStub(builder))
        self.assertTrue(worker.start(make_request("run-noisy")))
        self.assertTrue(worker.wait(3.0))
        final: WorkerUpdate = worker.poll()
        self.assertTrue(final.finished)
        self.assertFalse(final.running)
        self.assertIsNone(final.error)
        self.assertEqual([event.seq for event in final.events], [1, 2])
        self.assertEqual(
            [event.message for event in final.events], ["运行开始", "假会话正常完成"]
        )
        self.assertTrue(all(event.run_id == "run-noisy" for event in final.events))
        self.assertNotIn(
            "上一轮迟到事件", [event.message for event in final.events]
        )
        self.assertEqual(require_snapshot(final).event_seq, 2)
        self.assertEqual(worker.poll().events, ())

    def test_new_run_resets_event_cursor_and_isolates_previous_run(self) -> None:
        second_gate: threading.Event = threading.Event()
        sessions: list[FakeRunSession] = []

        def first_script(session: FakeRunSession) -> RunOutcome:
            session.emit("第一轮事件一")
            session.emit("第一轮事件二")
            return session.finish(
                RunStatus.COMPLETED, RunEndReason.MAX_GAMES_REACHED, "第一轮完成"
            )

        def second_script(session: FakeRunSession) -> RunOutcome:
            session.emit("第二轮事件一")
            if not second_gate.wait(5.0):
                return session.finish(
                    RunStatus.FAILED, RunEndReason.INTERNAL_ERROR, "等待放行超时"
                )
            session.emit("第二轮事件二")
            return session.finish(
                RunStatus.COMPLETED, RunEndReason.MAX_GAMES_REACHED, "第二轮完成"
            )

        def builder(request: RunRequest) -> RunSession:
            if request.run_id == "run-first":
                session: FakeRunSession = FakeRunSession(request.run_id, first_script)
            else:
                session = FakeRunSession(request.run_id, second_script)
            sessions.append(session)
            return session

        worker: AutoRunWorker = self.make_worker(SessionFactoryStub(builder))
        self.addCleanup(second_gate.set)
        self.assertTrue(worker.start(make_request("run-first")))
        self.assertTrue(worker.wait(3.0))
        first_final: WorkerUpdate = worker.poll()
        self.assertEqual(first_final.run_id, "run-first")
        self.assertEqual([event.seq for event in first_final.events], [1, 2, 3])
        self.assertEqual(
            [event.message for event in first_final.events],
            ["第一轮事件一", "第一轮事件二", "第一轮完成"],
        )
        self.assertEqual(require_outcome(first_final).run_id, "run-first")

        # 第二轮：游标必须重置为 0，事件从 seq 1 重新交付且不混入第一轮。
        self.assertTrue(worker.start(make_request("run-second")))
        self.assertTrue(wait_until(lambda: len(sessions) == 2))
        second_session: FakeRunSession = sessions[1]
        self.assertTrue(second_session.run_started.wait(2.0))
        self.assertTrue(wait_until(lambda: len(second_session.events()) >= 1))
        mid: WorkerUpdate = worker.poll()
        self.assertTrue(mid.running)
        self.assertFalse(mid.finished)
        self.assertEqual(mid.run_id, "run-second")
        self.assertEqual([event.seq for event in mid.events], [1])
        self.assertEqual([event.message for event in mid.events], ["第二轮事件一"])
        self.assertTrue(all(event.run_id == "run-second" for event in mid.events))
        self.assertEqual(require_snapshot(mid).run_id, "run-second")
        self.assertEqual(require_snapshot(mid).event_seq, 1)
        self.assertIsNone(mid.outcome)
        self.assertIsNone(mid.error)

        second_gate.set()
        self.assertTrue(worker.wait(3.0))
        second_final: WorkerUpdate = worker.poll()
        self.assertTrue(second_final.finished)
        self.assertFalse(second_final.running)
        self.assertEqual(second_final.run_id, "run-second")
        self.assertEqual([event.seq for event in second_final.events], [2, 3])
        self.assertEqual(
            [event.message for event in second_final.events],
            ["第二轮事件二", "第二轮完成"],
        )
        self.assertEqual(require_outcome(second_final).run_id, "run-second")
        self.assertEqual(require_snapshot(second_final).run_id, "run-second")
        self.assertEqual(worker.current_run_id, "run-second")
        self.assertEqual(worker.poll().events, ())


class StopSemanticsTest(_WorkerTestCase):
    def test_request_stop_forwards_and_run_stops_at_safety_checkpoint(self) -> None:
        sessions: list[FakeRunSession] = []

        def builder(request: RunRequest) -> RunSession:
            session: FakeRunSession = FakeRunSession(request.run_id, stop_aware_script)
            sessions.append(session)
            return session

        worker: AutoRunWorker = self.make_worker(SessionFactoryStub(builder))
        self.assertTrue(worker.start(make_request("run-stop")))
        self.assertTrue(wait_until(lambda: len(sessions) == 1))
        session: FakeRunSession = sessions[0]
        self.assertTrue(session.run_started.wait(2.0))
        self.assertTrue(wait_until(lambda: len(session.events()) >= 1))
        self.assertTrue(worker.is_running)
        stop_started: float = time.monotonic()
        self.assertTrue(worker.request_stop())
        self.assertLess(time.monotonic() - stop_started, 0.5)
        self.assertTrue(session.stop_requested.is_set(), "request_stop 应同步转发到 session")
        self.assertEqual(session.stop_call_count, 1)
        self.assertTrue(worker.wait(3.0))
        self.assertFalse(worker.is_running)
        final: WorkerUpdate = worker.poll()
        self.assertTrue(final.finished)
        self.assertFalse(final.running)
        self.assertIsNone(final.error)
        outcome: RunOutcome = require_outcome(final)
        self.assertEqual(outcome.status, RunStatus.STOPPED)
        self.assertEqual(outcome.reason, RunEndReason.USER_STOPPED)
        self.assertEqual(outcome.saved_games, 0)
        self.assertEqual([event.seq for event in final.events], [1, 2, 3])
        self.assertEqual(
            [event.message for event in final.events],
            ["运行中", "已到安全检查点", "已请求停止"],
        )
        self.assertEqual(final.events[-1].kind, EventKind.STOP_REQUESTED)
        final_snapshot: RunSnapshot = require_snapshot(final)
        self.assertEqual(final_snapshot.status, RunStatus.STOPPED)
        self.assertEqual(final_snapshot.session_state, SessionState.STOPPED)
        self.assertEqual(final_snapshot.event_seq, 3)
        # 结束后再请求停止：返回 False，不重复转发。
        self.assertFalse(worker.request_stop())
        self.assertEqual(session.stop_call_count, 1)
        self.assertEqual(worker.poll().events, ())

    def test_request_stop_before_session_exists_is_forwarded_before_run(self) -> None:
        factory: SessionFactoryStub = SessionFactoryStub()
        factory.gate = threading.Event()
        release_gate: threading.Event = factory.gate
        sessions: list[FakeRunSession] = []

        def builder(request: RunRequest) -> RunSession:
            session: FakeRunSession = FakeRunSession(request.run_id, stop_aware_script)
            sessions.append(session)
            return session

        factory.builder = builder
        worker: AutoRunWorker = self.make_worker(factory)
        self.addCleanup(release_gate.set)
        self.assertTrue(worker.start(make_request("run-race")))
        self.assertTrue(factory.entered.wait(2.0))
        self.assertTrue(worker.is_running)
        self.assertEqual(worker.current_run_id, "run-race")
        # factory 尚未返回 session：运行中但无快照/事件，poll 必须立即返回。
        pending: WorkerUpdate = worker.poll()
        self.assertTrue(pending.running)
        self.assertFalse(pending.finished)
        self.assertEqual(pending.run_id, "run-race")
        self.assertIsNone(pending.snapshot)
        self.assertEqual(pending.events, ())
        self.assertIsNone(pending.outcome)
        self.assertIsNone(pending.error)
        # 停止请求先到：当前没有 session 可转发，但必须记住并返回 True。
        self.assertTrue(worker.request_stop())
        self.assertEqual(sessions, [])
        self.assertFalse(worker.wait(0.02), "factory 仍被阻塞时运行尚未结束")
        release_gate.set()
        self.assertTrue(worker.wait(3.0))
        self.assertEqual(len(sessions), 1)
        session: FakeRunSession = sessions[0]
        self.assertTrue(
            session.stop_seen_before_run,
            "factory 创建期间的停止请求必须在 run() 开始前转发到 session",
        )
        self.assertTrue(session.stop_requested.is_set())
        self.assertEqual(session.stop_call_count, 1)
        final: WorkerUpdate = worker.poll()
        self.assertTrue(final.finished)
        self.assertFalse(final.running)
        self.assertIsNone(final.error)
        outcome: RunOutcome = require_outcome(final)
        self.assertEqual(outcome.status, RunStatus.STOPPED)
        self.assertEqual(outcome.reason, RunEndReason.USER_STOPPED)
        self.assertEqual([event.seq for event in final.events], [1, 2, 3])
        self.assertEqual(require_snapshot(final).status, RunStatus.STOPPED)

    def test_request_stop_only_signals_and_never_force_kills_the_session(self) -> None:
        release: threading.Event = threading.Event()
        sessions: list[FakeRunSession] = []

        def script(session: FakeRunSession) -> RunOutcome:
            session.emit("已发送原子动作，等待收尾")
            if not release.wait(5.0):
                return session.finish(
                    RunStatus.FAILED, RunEndReason.INTERNAL_ERROR, "测试放行超时"
                )
            session.emit("收尾完成")
            return session.finish(
                RunStatus.COMPLETED,
                RunEndReason.MAX_GAMES_REACHED,
                "按原计划完成",
                saved_games=1,
            )

        def builder(request: RunRequest) -> RunSession:
            session: FakeRunSession = FakeRunSession(request.run_id, script)
            sessions.append(session)
            return session

        worker: AutoRunWorker = self.make_worker(SessionFactoryStub(builder))
        self.addCleanup(release.set)
        self.assertTrue(worker.start(make_request("run-no-force")))
        self.assertTrue(wait_until(lambda: len(sessions) == 1))
        session: FakeRunSession = sessions[0]
        self.assertTrue(session.run_started.wait(2.0))
        self.assertTrue(wait_until(lambda: len(session.events()) >= 1))
        self.assertTrue(worker.request_stop())
        self.assertTrue(session.stop_requested.is_set())
        # 会话尚未到安全检查点：宿主不得杀线程、不得伪造 STOPPED、不得提前给 outcome。
        self.assertTrue(worker.is_running)
        mid: WorkerUpdate = worker.poll()
        self.assertTrue(mid.running)
        self.assertFalse(mid.finished)
        self.assertIsNone(mid.outcome)
        self.assertEqual([event.seq for event in mid.events], [1])
        self.assertEqual(session.stop_call_count, 1)
        release.set()
        self.assertTrue(worker.wait(3.0))
        self.assertFalse(worker.is_running)
        final: WorkerUpdate = worker.poll()
        self.assertTrue(final.finished)
        self.assertFalse(final.running)
        self.assertIsNone(final.error)
        outcome: RunOutcome = require_outcome(final)
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(outcome.reason, RunEndReason.MAX_GAMES_REACHED)
        self.assertEqual(outcome.message, "按原计划完成")
        self.assertEqual([event.seq for event in final.events], [2, 3])
        self.assertEqual(
            [event.message for event in final.events], ["收尾完成", "按原计划完成"]
        )
        self.assertEqual(session.stop_call_count, 1, "宿主不应重复/持续发送停止信号")


class FailureHandlingTest(_WorkerTestCase):
    def test_factory_exception_records_error_logs_traceback_and_allows_restart(self) -> None:
        factory: SessionFactoryStub = SessionFactoryStub()
        factory.error = RuntimeError("工厂爆炸")
        worker: AutoRunWorker = self.make_worker(factory)
        with self.assertLogs(LOGGER_NAME, level="ERROR") as captured:
            self.assertTrue(worker.start(make_request("run-factory-fail")))
            self.assertTrue(worker.wait(3.0))
            failed: WorkerUpdate = worker.poll()
        self.assertTrue(failed.finished)
        self.assertFalse(failed.running)
        self.assertEqual(failed.run_id, "run-factory-fail")
        self.assertIsNone(failed.snapshot)
        self.assertEqual(failed.events, ())
        self.assertIsNone(failed.outcome)
        error_text: str = require_error(failed)
        self.assertIn("RuntimeError", error_text)
        self.assertIn("工厂爆炸", error_text)
        log_text: str = "\n".join(captured.output)
        self.assertIn("Traceback", log_text)
        self.assertIn("工厂爆炸", log_text)
        self.assertFalse(worker.is_running)
        # 失败后允许开始新 run，且旧错误/旧状态不泄漏到新 run。
        factory.error = None
        self.assertTrue(worker.start(make_request("run-after-factory-fail")))
        self.assertTrue(worker.wait(3.0))
        recovered: WorkerUpdate = worker.poll()
        self.assertTrue(recovered.finished)
        self.assertFalse(recovered.running)
        self.assertEqual(recovered.run_id, "run-after-factory-fail")
        self.assertIsNone(recovered.error)
        outcome: RunOutcome = require_outcome(recovered)
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(outcome.run_id, "run-after-factory-fail")
        self.assertEqual([event.seq for event in recovered.events], [1, 2])
        self.assertEqual(require_snapshot(recovered).event_seq, 2)

    def test_run_exception_preserves_collected_snapshot_events_and_allows_restart(self) -> None:
        sessions: list[FakeRunSession] = []

        def failing_script(session: FakeRunSession) -> RunOutcome:
            session.emit("已收集事件一")
            session.emit("已收集事件二")
            raise RuntimeError("会话爆炸")

        def builder(request: RunRequest) -> RunSession:
            session: FakeRunSession
            if request.run_id == "run-broken":
                session = FakeRunSession(request.run_id, failing_script)
            else:
                session = FakeRunSession(request.run_id)
            sessions.append(session)
            return session

        worker: AutoRunWorker = self.make_worker(SessionFactoryStub(builder))
        with self.assertLogs(LOGGER_NAME, level="ERROR") as captured:
            self.assertTrue(worker.start(make_request("run-broken")))
            self.assertTrue(worker.wait(3.0))
            failed: WorkerUpdate = worker.poll()
        self.assertTrue(failed.finished)
        self.assertFalse(failed.running)
        self.assertEqual(failed.run_id, "run-broken")
        self.assertIsNone(failed.outcome)
        error_text: str = require_error(failed)
        self.assertIn("RuntimeError", error_text)
        self.assertIn("会话爆炸", error_text)
        # 异常前已收集的快照/事件必须保留，且不伪造终态。
        failed_snapshot: RunSnapshot = require_snapshot(failed)
        self.assertEqual(failed_snapshot.run_id, "run-broken")
        self.assertEqual(failed_snapshot.event_seq, 2)
        self.assertEqual(failed_snapshot.message, "已收集事件二")
        self.assertEqual(failed_snapshot.status, RunStatus.RUNNING)
        self.assertEqual([event.seq for event in failed.events], [1, 2])
        self.assertEqual(
            [event.message for event in failed.events],
            ["已收集事件一", "已收集事件二"],
        )
        log_text: str = "\n".join(captured.output)
        self.assertIn("Traceback", log_text)
        self.assertIn("会话爆炸", log_text)
        self.assertEqual(worker.poll().events, (), "终态后不得重复交付事件")
        self.assertFalse(worker.is_running)
        # 失败后允许重新开始；新 run 的事件从 seq 1 重新交付且不混入旧 run。
        self.assertTrue(worker.start(make_request("run-recovered")))
        self.assertTrue(worker.wait(3.0))
        recovered: WorkerUpdate = worker.poll()
        self.assertTrue(recovered.finished)
        self.assertFalse(recovered.running)
        self.assertEqual(recovered.run_id, "run-recovered")
        self.assertIsNone(recovered.error)
        recovered_outcome: RunOutcome = require_outcome(recovered)
        self.assertEqual(recovered_outcome.status, RunStatus.COMPLETED)
        self.assertEqual([event.seq for event in recovered.events], [1, 2])
        self.assertEqual(
            [event.message for event in recovered.events],
            ["运行开始", "假会话正常完成"],
        )
        self.assertTrue(
            all(event.run_id == "run-recovered" for event in recovered.events)
        )
        self.assertEqual(len(sessions), 2)

    def test_base_exception_is_not_swallowed_but_state_is_finalized(self) -> None:
        sessions: list[FakeRunSession] = []

        def fatal_script(session: FakeRunSession) -> RunOutcome:
            session.emit("即将致命中断")
            raise SimulatedFatalSignal("致命信号")

        def builder(request: RunRequest) -> RunSession:
            session: FakeRunSession
            if request.run_id == "run-fatal":
                session = FakeRunSession(request.run_id, fatal_script)
            else:
                session = FakeRunSession(request.run_id)
            sessions.append(session)
            return session

        worker: AutoRunWorker = self.make_worker(SessionFactoryStub(builder))
        hook_called: threading.Event = threading.Event()
        hook_lock: threading.Lock = threading.Lock()
        captured: list[BaseException] = []
        original_hook: Callable[[threading.ExceptHookArgs], None] = threading.excepthook

        def capture_hook(args: threading.ExceptHookArgs) -> None:
            value: BaseException | None = args.exc_value
            if value is not None:
                with hook_lock:
                    captured.append(value)
                hook_called.set()

        threading.excepthook = capture_hook
        self.addCleanup(setattr, threading, "excepthook", original_hook)
        with self.assertLogs(LOGGER_NAME, level="ERROR") as logs:
            self.assertTrue(worker.start(make_request("run-fatal")))
            self.assertTrue(worker.wait(3.0))
            failed: WorkerUpdate = worker.poll()
        self.assertTrue(
            hook_called.wait(2.0),
            "BaseException 必须冒泡到 threading.excepthook，而不是被宿主吞掉",
        )
        self.assertEqual(len(captured), 1)
        self.assertIsInstance(captured[0], SimulatedFatalSignal)
        self.assertEqual(str(captured[0]), "致命信号")
        self.assertTrue(failed.finished)
        self.assertFalse(failed.running)
        self.assertEqual(failed.run_id, "run-fatal")
        self.assertIsNone(failed.outcome)
        error_text: str = require_error(failed)
        self.assertIn("SimulatedFatalSignal", error_text)
        self.assertIn("致命信号", error_text)
        self.assertEqual(require_snapshot(failed).event_seq, 1)
        self.assertEqual([event.seq for event in failed.events], [1])
        log_text: str = "\n".join(logs.output)
        self.assertIn("Traceback", log_text)
        self.assertIn("致命信号", log_text)
        # 致命异常后状态已收尾，也允许重新开始新的 run。
        self.assertTrue(worker.start(make_request("run-after-fatal")))
        self.assertTrue(worker.wait(3.0))
        recovered: WorkerUpdate = worker.poll()
        self.assertTrue(recovered.finished)
        self.assertFalse(recovered.running)
        self.assertIsNone(recovered.error)
        self.assertEqual(require_outcome(recovered).status, RunStatus.COMPLETED)
        self.assertEqual(recovered.run_id, "run-after-fatal")
        self.assertEqual(len(sessions), 2)


class CloseSemanticsTest(_WorkerTestCase):
    def _start_stop_aware_worker(
        self, run_id: str
    ) -> tuple[AutoRunWorker, FakeRunSession]:
        """启动一个等待 request_stop 的假会话，返回已运行到等待点的 worker/session。"""
        sessions: list[FakeRunSession] = []

        def builder(request: RunRequest) -> RunSession:
            session: FakeRunSession = FakeRunSession(request.run_id, stop_aware_script)
            sessions.append(session)
            return session

        worker: AutoRunWorker = self.make_worker(SessionFactoryStub(builder))
        self.assertTrue(worker.start(make_request(run_id)))
        self.assertTrue(wait_until(lambda: len(sessions) == 1))
        session: FakeRunSession = sessions[0]
        self.assertTrue(session.run_started.wait(2.0))
        self.assertTrue(wait_until(lambda: len(session.events()) >= 1))
        return worker, session

    def _assert_closed_after_worker_exit(
        self, worker: AutoRunWorker, session: FakeRunSession
    ) -> None:
        """断言无参/无限 close 确实等到了工作线程退出并保留了终态与未消费事件。"""
        self.assertTrue(worker.is_closed)
        self.assertFalse(worker.is_running)
        self.assertTrue(session.stop_requested.is_set())
        self.assertEqual(session.stop_call_count, 1)
        self.assertEqual(
            [thread for thread in threading.enumerate() if thread.name == self.thread_name],
            [],
            "close() 返回后工作线程应已退出（默认/无限 timeout 必须等满 join）",
        )
        final: WorkerUpdate = worker.poll()
        self.assertTrue(final.finished)
        self.assertFalse(final.running)
        self.assertIsNone(final.error)
        self.assertEqual(require_outcome(final).status, RunStatus.STOPPED)
        self.assertEqual([event.seq for event in final.events], [1, 2, 3])
        self.assertEqual(worker.poll().events, ())

    def test_close_default_timeout_waits_until_worker_finishes(self) -> None:
        worker, session = self._start_stop_aware_worker("run-close-default")
        worker.close()
        self._assert_closed_after_worker_exit(worker, session)

    def test_close_positive_infinity_waits_until_worker_finishes(self) -> None:
        worker, session = self._start_stop_aware_worker("run-close-inf")
        worker.close(timeout=float("inf"))
        self._assert_closed_after_worker_exit(worker, session)

    def test_close_requests_stop_joins_and_is_idempotent(self) -> None:
        sessions: list[FakeRunSession] = []

        def builder(request: RunRequest) -> RunSession:
            session: FakeRunSession = FakeRunSession(request.run_id, stop_aware_script)
            sessions.append(session)
            return session

        factory: SessionFactoryStub = SessionFactoryStub(builder)
        worker: AutoRunWorker = self.make_worker(factory)
        self.assertTrue(worker.start(make_request("run-close")))
        self.assertTrue(wait_until(lambda: len(sessions) == 1))
        session: FakeRunSession = sessions[0]
        self.assertTrue(session.run_started.wait(2.0))
        self.assertTrue(wait_until(lambda: len(session.events()) >= 1))
        close_started: float = time.monotonic()
        worker.close(timeout=3.0)
        self.assertLess(time.monotonic() - close_started, 2.0)
        self.assertTrue(worker.is_closed)
        self.assertFalse(worker.is_running)
        self.assertTrue(session.stop_requested.is_set(), "close 必须先请求停止")
        self.assertEqual(session.stop_call_count, 1)
        self.assertEqual(
            [thread for thread in threading.enumerate() if thread.name == self.thread_name],
            [],
            "close 返回后工作线程应已退出",
        )
        final: WorkerUpdate = worker.poll()
        self.assertTrue(final.finished)
        self.assertFalse(final.running)
        self.assertIsNone(final.error)
        outcome: RunOutcome = require_outcome(final)
        self.assertEqual(outcome.status, RunStatus.STOPPED)
        self.assertEqual(outcome.reason, RunEndReason.USER_STOPPED)
        self.assertEqual([event.seq for event in final.events], [1, 2, 3])
        # close 幂等；关闭后拒绝新 run，也不再转发停止；终态与游标保持。
        worker.close(timeout=0.0)
        worker.close()
        self.assertTrue(worker.is_closed)
        self.assertFalse(worker.start(make_request("run-after-close")))
        self.assertFalse(worker.request_stop())
        self.assertEqual(len(factory.requests), 1)
        self.assertEqual(worker.current_run_id, "run-close")
        after: WorkerUpdate = worker.poll()
        self.assertEqual(after.events, ())
        self.assertEqual(after.outcome, outcome)
        self.assertTrue(after.finished)

    def test_close_timeout_does_not_kill_thread_and_can_be_retried(self) -> None:
        release: threading.Event = threading.Event()
        sessions: list[FakeRunSession] = []

        def script(session: FakeRunSession) -> RunOutcome:
            session.emit("开始收尾等待")
            if not release.wait(5.0):
                return session.finish(
                    RunStatus.FAILED, RunEndReason.INTERNAL_ERROR, "测试放行超时"
                )
            session.emit("收尾完成")
            return session.finish(
                RunStatus.COMPLETED,
                RunEndReason.MAX_GAMES_REACHED,
                "完成",
                saved_games=1,
            )

        def builder(request: RunRequest) -> RunSession:
            session: FakeRunSession = FakeRunSession(request.run_id, script)
            sessions.append(session)
            return session

        worker: AutoRunWorker = self.make_worker(SessionFactoryStub(builder))
        self.addCleanup(release.set)
        self.assertTrue(worker.start(make_request("run-close-timeout")))
        self.assertTrue(wait_until(lambda: len(sessions) == 1))
        session: FakeRunSession = sessions[0]
        self.assertTrue(session.run_started.wait(2.0))
        self.assertTrue(wait_until(lambda: len(session.events()) >= 1))
        close_started: float = time.monotonic()
        with self.assertLogs(LOGGER_NAME, level="WARNING") as close_logs:
            worker.close(timeout=0.02)
        elapsed: float = time.monotonic() - close_started
        self.assertIn("close 等待运行工作线程超时", "\n".join(close_logs.output))
        self.assertLess(elapsed, 1.0, "close(timeout) 不得无限等待")
        self.assertTrue(worker.is_closed)
        self.assertTrue(worker.is_running, "close 超时不得强杀仍在收尾的工作线程")
        self.assertFalse(worker.start(make_request("run-after-timeout-close")))
        self.assertTrue(session.stop_requested.is_set(), "close 超时前仍已转发停止")
        self.assertEqual(session.stop_call_count, 1)
        alive_threads: list[threading.Thread] = [
            thread
            for thread in threading.enumerate()
            if thread.name == self.thread_name and thread.is_alive()
        ]
        self.assertEqual(len(alive_threads), 1)
        # 会话不检查停止：释放后按原计划完成；关闭不清空未消费的事件与终态。
        mid: WorkerUpdate = worker.poll()
        self.assertTrue(mid.running)
        self.assertFalse(mid.finished)
        self.assertEqual([event.seq for event in mid.events], [1])
        release.set()
        self.assertTrue(worker.wait(3.0))
        final: WorkerUpdate = worker.poll()
        self.assertTrue(final.finished)
        self.assertFalse(final.running)
        self.assertIsNone(final.error)
        outcome: RunOutcome = require_outcome(final)
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(outcome.reason, RunEndReason.MAX_GAMES_REACHED)
        self.assertEqual([event.seq for event in final.events], [2, 3])
        self.assertEqual(
            [event.message for event in final.events], ["收尾完成", "完成"]
        )
        self.assertEqual(require_snapshot(final).status, RunStatus.COMPLETED)
        # 再次 close 可正常 join 且幂等。
        worker.close(timeout=3.0)
        self.assertEqual(
            [
                thread
                for thread in threading.enumerate()
                if thread.name == self.thread_name and thread.is_alive()
            ],
            [],
        )
        self.assertTrue(worker.is_closed)
        self.assertFalse(worker.is_running)

    def test_close_after_finished_run_keeps_terminal_update_without_replaying_events(self) -> None:
        factory: SessionFactoryStub = SessionFactoryStub()
        worker: AutoRunWorker = self.make_worker(factory)
        self.assertTrue(worker.start(make_request("run-done")))
        self.assertTrue(worker.wait(3.0))
        before: WorkerUpdate = worker.poll()
        self.assertTrue(before.finished)
        self.assertEqual([event.seq for event in before.events], [1, 2])
        worker.close(timeout=3.0)
        self.assertTrue(worker.is_closed)
        self.assertFalse(worker.is_running)
        after: WorkerUpdate = worker.poll()
        self.assertEqual(after.events, (), "close 不得重置游标或重放已交付事件")
        self.assertEqual(after.outcome, before.outcome)
        self.assertEqual(after.snapshot, before.snapshot)
        self.assertEqual(after.run_id, before.run_id)
        self.assertTrue(after.finished)
        self.assertFalse(after.running)
        self.assertFalse(worker.start(make_request("run-blocked-after-close")))
        self.assertEqual(len(factory.requests), 1)
        self.assertEqual(worker.current_run_id, "run-done")

    def test_close_before_start_rejects_new_runs_and_poll_stays_empty(self) -> None:
        factory: SessionFactoryStub = SessionFactoryStub()
        worker: AutoRunWorker = self.make_worker(factory)
        worker.close()
        worker.close(timeout=0.0)
        self.assertTrue(worker.is_closed)
        self.assertFalse(worker.is_running)
        self.assertFalse(worker.start(make_request("run-never")))
        self.assertFalse(worker.request_stop())
        self.assertEqual(factory.requests, [])
        self.assertEqual(
            worker.poll(),
            WorkerUpdate(
                run_id=None,
                snapshot=None,
                events=(),
                outcome=None,
                error=None,
                running=False,
                finished=False,
            ),
        )
        self.assertIsNone(worker.current_run_id)


class RealAutomationEngineIntegrationTest(_WorkerTestCase):
    """真实 P2 AutomationEngine（假世界/手动时钟）作为 RunSession 的集成测试。"""

    ledger: JsonActionLedger

    def setUp(self) -> None:
        super().setUp()
        tmp_dir: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        self.ledger = make_ledger(tmp_dir.name)

    def test_real_engine_runs_in_worker_and_poll_reads_readonly_while_active(self) -> None:
        config: RunConfig = make_config(max_games=1)
        world: _PausingValuationWorld = _PausingValuationWorld(config)
        self.addCleanup(world.pause_release.set)
        engines: list[AutomationEngine] = []

        def factory(request: RunRequest) -> RunSession:
            engine: AutomationEngine = make_engine(
                world,
                self.ledger,
                run_id=request.run_id,
                config=request.config,
            )
            engines.append(engine)
            return engine

        self.assertIsInstance(factory, RunSessionFactory)
        worker: AutoRunWorker = self.make_worker(factory)
        self.assertTrue(worker.start(RunRequest(run_id="run-engine", config=config)))
        self.assertTrue(world.pause_entered.wait(3.0), "真实引擎应已运行到 estimate")
        self.assertEqual(len(engines), 1)
        engine: AutomationEngine = engines[0]
        self.assertIsInstance(engine, RunSession)
        self.assertTrue(worker.is_running)
        # 此时 engine.run() 正阻塞在 estimate 中（工作线程内），主线程只读 poll。
        poll_started: float = time.monotonic()
        first: WorkerUpdate = worker.poll()
        self.assertLess(time.monotonic() - poll_started, 0.5)
        self.assertTrue(first.running)
        self.assertFalse(first.finished)
        self.assertEqual(first.run_id, "run-engine")
        self.assertIsNone(first.outcome)
        self.assertIsNone(first.error)
        snapshot: RunSnapshot = require_snapshot(first)
        self.assertEqual(snapshot.run_id, "run-engine")
        self.assertEqual(snapshot.status, RunStatus.RUNNING)
        self.assertEqual(snapshot.session_state, SessionState.IN_GAME)
        self.assertGreater(snapshot.event_seq, 0)
        self.assertEqual(snapshot, engine.snapshot())
        self.assertGreater(len(first.events), 0)
        first_seqs: list[int] = [event.seq for event in first.events]
        self.assertEqual(first_seqs, list(range(1, len(first_seqs) + 1)))
        self.assertTrue(all(event.run_id == "run-engine" for event in first.events))
        self.assertEqual(
            list(engine.events())[: len(first.events)], list(first.events)
        )
        # 暂停期间再次 poll：不阻塞、不重复旧事件、快照稳定。
        second: WorkerUpdate = worker.poll()
        self.assertTrue(second.running)
        self.assertFalse(second.finished)
        self.assertEqual(second.events, ())
        self.assertEqual(require_snapshot(second), snapshot)
        # 放行：引擎在工作线程中跑完并保存 1 局。
        world.pause_release.set()
        self.assertTrue(worker.wait(5.0))
        self.assertFalse(worker.is_running)
        final: WorkerUpdate = worker.poll()
        self.assertTrue(final.finished)
        self.assertFalse(final.running)
        self.assertIsNone(final.error)
        outcome: RunOutcome = require_outcome(final)
        self.assertEqual(outcome.run_id, "run-engine")
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(outcome.reason, RunEndReason.MAX_GAMES_REACHED)
        self.assertEqual(outcome.saved_games, 1)
        final_snapshot: RunSnapshot = require_snapshot(final)
        self.assertEqual(final_snapshot.status, RunStatus.COMPLETED)
        self.assertEqual(final_snapshot.session_state, SessionState.COMPLETED)
        engine_events: tuple[RunEvent, ...] = engine.events()
        self.assertEqual(final_snapshot.event_seq, len(engine_events))
        # 整个运行期间通过 poll 交付的事件：连续、有序、无重无漏，等于引擎最终事件序列。
        delivered: list[RunEvent] = [*first.events, *second.events, *final.events]
        self.assertEqual(
            [event.seq for event in delivered],
            list(range(1, len(engine_events) + 1)),
        )
        self.assertEqual(
            [event.message for event in delivered],
            [event.message for event in engine_events],
        )
        self.assertEqual(
            [event.kind for event in delivered],
            [event.kind for event in engine_events],
        )
        self.assertEqual(worker.poll().events, ())
        self.assertEqual(len(world.saved_records), 1)
        self.assertEqual(world.hand_calls.count("submit_bid"), 1)
        self.assertEqual(len(self.ledger.pending_actions()), 0)

    def test_request_stop_reaches_real_engine_at_next_safety_checkpoint(self) -> None:
        config: RunConfig = make_config(max_games=1)
        world: _PausingValuationWorld = _PausingValuationWorld(config)
        self.addCleanup(world.pause_release.set)
        engines: list[AutomationEngine] = []

        def factory(request: RunRequest) -> RunSession:
            engine: AutomationEngine = make_engine(
                world,
                self.ledger,
                run_id=request.run_id,
                config=request.config,
            )
            engines.append(engine)
            return engine

        worker: AutoRunWorker = self.make_worker(factory)
        self.assertTrue(worker.start(RunRequest(run_id="run-engine-stop", config=config)))
        self.assertTrue(world.pause_entered.wait(3.0), "真实引擎应已运行到 estimate")
        self.assertEqual(len(engines), 1)
        engine: AutomationEngine = engines[0]
        # 引擎正在 estimate 中；UI 线程请求停止只登记，不打断当前动作。
        self.assertTrue(worker.request_stop())
        self.assertTrue(worker.is_running)
        self.assertFalse(world.pause_release.is_set())
        world.pause_release.set()
        self.assertTrue(worker.wait(5.0))
        self.assertFalse(worker.is_running)
        final: WorkerUpdate = worker.poll()
        self.assertTrue(final.finished)
        self.assertFalse(final.running)
        self.assertIsNone(final.error)
        outcome: RunOutcome = require_outcome(final)
        self.assertEqual(outcome.status, RunStatus.STOPPED)
        self.assertEqual(outcome.reason, RunEndReason.USER_STOPPED_ACTIVE_ROUND)
        self.assertEqual(outcome.saved_games, 0)
        # 停止在下一个安全检查点生效：不再出价、不提交、不自动退出/ESC。
        self.assertEqual(len(world.valuation_inputs), 1)
        self.assertEqual(len(world.bidding_inputs), 0)
        self.assertEqual(len(world.saved_records), 0)
        self.assertNotIn("submit_bid", world.hand_calls)
        self.assertNotIn("open_exit_confirm", world.hand_calls)
        self.assertNotIn("confirm_exit", world.hand_calls)
        self.assertEqual(len(self.ledger.pending_actions()), 0)
        final_snapshot: RunSnapshot = require_snapshot(final)
        self.assertEqual(final_snapshot.status, RunStatus.STOPPED)
        self.assertEqual(final_snapshot.session_state, SessionState.STOPPED)
        self.assertEqual(final_snapshot.event_seq, len(engine.events()))
        self.assertGreater(len(final.events), 0)
        self.assertEqual(final.events[-1].kind, EventKind.STOP_REQUESTED)
        self.assertEqual(
            [event.seq for event in final.events],
            list(range(1, len(engine.events()) + 1)),
        )
        self.assertFalse(worker.request_stop(), "结束后再请求停止返回 False")
        self.assertEqual(worker.poll().events, ())

    def test_poll_drain_stays_consistent_during_concurrent_real_engine_execution(self) -> None:
        config: RunConfig = make_config(max_games=10)
        world: FakeAuctionWorld = FakeAuctionWorld(config)
        engines: list[AutomationEngine] = []

        def factory(request: RunRequest) -> RunSession:
            engine: AutomationEngine = make_engine(
                world,
                self.ledger,
                run_id=request.run_id,
                config=request.config,
            )
            engines.append(engine)
            return engine

        worker: AutoRunWorker = self.make_worker(factory, poll_interval_seconds=0.005)
        self.assertTrue(worker.start(RunRequest(run_id="run-engine-stress", config=config)))
        collected: list[RunEvent] = []
        final: WorkerUpdate = worker.poll()
        collected.extend(final.events)
        poll_count: int = 1
        deadline: float = time.monotonic() + 15.0
        # 主线程持续 poll，同时真实引擎在工作线程里为 10 局连续发事件/写账本。
        while not final.finished and time.monotonic() < deadline:
            time.sleep(0.0005)
            final = worker.poll()
            poll_count += 1
            collected.extend(final.events)
        self.assertTrue(final.finished, "真实引擎压力运行未在超时内结束")
        self.assertGreater(poll_count, 10, "应有多次 poll 与真实引擎执行并发发生")
        self.assertEqual(len(engines), 1)
        engine: AutomationEngine = engines[0]
        engine_events: tuple[RunEvent, ...] = engine.events()
        self.assertGreater(len(engine_events), 0)
        # 并发轮询期间事件仍按 seq 连续、无重无漏，完全等于引擎最终事件序列。
        self.assertEqual(
            [event.seq for event in collected],
            list(range(1, len(engine_events) + 1)),
        )
        self.assertEqual(
            [event.message for event in collected],
            [event.message for event in engine_events],
        )
        self.assertEqual(
            [event.kind for event in collected],
            [event.kind for event in engine_events],
        )
        self.assertTrue(all(event.run_id == "run-engine-stress" for event in collected))
        self.assertTrue(final.finished)
        self.assertFalse(final.running)
        self.assertIsNone(final.error)
        outcome: RunOutcome = require_outcome(final)
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(outcome.reason, RunEndReason.MAX_GAMES_REACHED)
        self.assertEqual(outcome.saved_games, 10)
        final_snapshot: RunSnapshot = require_snapshot(final)
        self.assertEqual(final_snapshot.status, RunStatus.COMPLETED)
        self.assertEqual(final_snapshot.event_seq, len(engine_events))
        self.assertEqual(len(world.saved_records), 10)
        self.assertEqual(len(self.ledger.pending_actions()), 0)
        self.assertEqual(worker.poll().events, ())


if __name__ == "__main__":
    unittest.main()
