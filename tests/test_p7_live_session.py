"""P7 实机会话装配与 worker 传入 BuiltRun.assembly 的离线测试（不触碰真实游戏）。"""

from __future__ import annotations

import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path

from nte_auction.app.assembly import ModelAssembly, assemble_models
from nte_auction.app.live_session import RealRunSession, RealRunSessionFactory
from nte_auction.app.model_catalog import ModelCatalog
from nte_auction.app.paths import ApplicationPaths
from nte_auction.app.run_worker import AutoRunWorker, RunSession
from nte_auction.domain.config import RunRequest, TimingConfig
from nte_auction.domain.enums import RunEndReason, RunStatus
from nte_auction.domain.observations import PreflightReport
from nte_auction.models.bidding.simple_linear import SimpleLinearSettings
from nte_auction.storage import SqliteGameStore
from tests.app_runtime_test_helpers import FakeRunSession
from tests.automation_test_helpers import DEFAULT_TEST_TIMING, make_config


def _assembly(catalog: ModelCatalog, *, trend_weight: float = 1.0) -> ModelAssembly:
    valuation = catalog.valuation_models[0]
    bidding = catalog.bidding_models[0]
    settings = replace(bidding.default_settings, trend_weight=trend_weight)
    return assemble_models(
        catalog,
        valuation_model_id=valuation.model_id,
        valuation_config=valuation.default_config_name,
        bidding_model_id=bidding.model_id,
        bidding_settings=settings,
    )


def _request(assembly: ModelAssembly, *, run_id: str = "run-p7-smoke") -> RunRequest:
    timing: TimingConfig = replace(
        DEFAULT_TEST_TIMING,
        poll_interval_seconds=0.01,
        observation_timeout_seconds=0.05,
        action_timeout_seconds=0.05,
        result_timeout_seconds=0.1,
        round_time_budget_seconds=1.0,
        bid_reserve_seconds=0.1,
        instrument_apply_budget_seconds=0.1,
        report_check_budget_seconds=0.05,
    )
    config = replace(
        make_config(max_games=1, timing=timing),
        provenance=assembly.provenance,
    )
    return RunRequest(run_id=run_id, config=config)


class _NoneObserver:
    last_error: str | None = "抓屏不可用（测试注入）"

    def __init__(self) -> None:
        self.calls = 0

    def observe(self, *, frame_id: int, batch_id: int) -> None:
        self.calls += 1
        return None

    def capture_stable(
        self,
        *,
        frame_id: int,
        batch_id: int,
        roi: tuple[int, int, int, int] | None = None,
    ):
        return None


class _FakeEnvironment:
    def __init__(self) -> None:
        self.calls: list[object] = []

    def preflight(self, config: object) -> PreflightReport:
        self.calls.append(config)
        return PreflightReport(ok=True, blockers=())


class _AssemblyFactory:
    """记录 (request, assembly) 并返回简单假会话；用于验证 worker 透传。"""

    def __init__(self, session: RunSession | None = None) -> None:
        self.calls: list[tuple[RunRequest, ModelAssembly | None]] = []
        self._session = session

    def __call__(
        self, request: RunRequest, assembly: ModelAssembly | None = None
    ) -> RunSession:
        self.calls.append((request, assembly))
        return self._session if self._session is not None else FakeRunSession(request.run_id)


class _LegacyFactory:
    """只接受 request 的 P6 风格工厂；验证向后兼容与 P7 的严格装配要求。"""

    def __init__(self) -> None:
        self.calls: list[RunRequest] = []

    def __call__(self, request: RunRequest) -> RunSession:
        self.calls.append(request)
        return FakeRunSession(request.run_id)


class WorkerAssemblyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog: ModelCatalog = ModelCatalog.load_default()
        cls.assembly: ModelAssembly = _assembly(cls.catalog)

    def test_start_forwards_assembly_to_factory(self) -> None:
        factory = _AssemblyFactory()
        worker = AutoRunWorker(factory)
        request = _request(self.assembly)
        self.assertTrue(worker.start(request, assembly=self.assembly))
        self.assertTrue(worker.wait(3.0))
        update = worker.poll()
        self.assertTrue(update.finished)
        self.assertEqual(len(factory.calls), 1)
        received_request, received_assembly = factory.calls[0]
        self.assertIs(received_request, request)
        self.assertIs(received_assembly, self.assembly)
        worker.close(1.0)

    def test_start_without_assembly_still_supports_legacy_factory(self) -> None:
        factory = _LegacyFactory()
        worker = AutoRunWorker(factory)
        request = _request(self.assembly)
        self.assertTrue(worker.start(request))
        self.assertTrue(worker.wait(3.0))
        self.assertEqual(len(factory.calls), 1)
        self.assertIs(factory.calls[0], request)
        worker.close(1.0)

    def test_legacy_factory_used_with_assembly_fails_clearly(self) -> None:
        factory = _LegacyFactory()
        worker = AutoRunWorker(factory)
        request = _request(self.assembly)
        self.assertTrue(worker.start(request, assembly=self.assembly))
        self.assertTrue(worker.wait(3.0))
        update = worker.poll()
        self.assertIsNone(update.outcome)
        self.assertIsNotNone(update.error)
        if update.error is not None:
            self.assertIn("创建运行会话失败", update.error)
            self.assertIn("TypeError", update.error)
        self.assertEqual(factory.calls, [])
        worker.close(1.0)

    def test_bad_assembly_type_is_rejected_without_starting_thread(self) -> None:
        factory = _AssemblyFactory()
        worker = AutoRunWorker(factory)
        request = _request(self.assembly)
        with self.assertRaises(TypeError):
            worker.start(request, assembly="not-an-assembly")  # type: ignore[arg-type]
        self.assertFalse(worker.is_running)
        self.assertIsNone(worker.current_run_id)
        self.assertEqual(factory.calls, [])
        worker.close(0.1)

    def test_assembly_provenance_mismatch_is_rejected_without_run(self) -> None:
        factory = _AssemblyFactory()
        worker = AutoRunWorker(factory)
        request = _request(self.assembly)
        other_assembly = _assembly(self.catalog, trend_weight=1.5)
        self.assertNotEqual(other_assembly.provenance, self.assembly.provenance)
        with self.assertRaisesRegex(ValueError, "完全一致"):
            worker.start(request, assembly=other_assembly)
        self.assertFalse(worker.is_running)
        self.assertIsNone(worker.current_run_id)
        self.assertEqual(factory.calls, [])
        worker.close(0.1)

    def test_request_without_provenance_rejected_when_assembly_given(self) -> None:
        factory = _AssemblyFactory()
        worker = AutoRunWorker(factory)
        request = RunRequest(
            run_id="no-provenance",
            config=replace(make_config(max_games=1), provenance=None),
        )
        with self.assertRaisesRegex(ValueError, "provenance"):
            worker.start(request, assembly=self.assembly)
        self.assertFalse(worker.is_running)
        worker.close(0.1)


class RealRunSessionFactoryTests(unittest.TestCase):
    catalog: ModelCatalog
    assembly: ModelAssembly

    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = ModelCatalog.load_default()
        cls.assembly = _assembly(cls.catalog)

    def setUp(self) -> None:
        self.tmp: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.paths: ApplicationPaths = ApplicationPaths.for_runtime_dir(Path(self.tmp.name))
        self.paths.ensure_directories()
        self.store: SqliteGameStore = SqliteGameStore(self.paths.database_path)
        self._factories: list[RealRunSessionFactory] = []

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def _factory(self, **kwargs: object) -> RealRunSessionFactory:
        params: dict[str, object] = {
            "paths": self.paths,
            "store": self.store,
        }
        params.update(kwargs)
        factory: RealRunSessionFactory = RealRunSessionFactory(**params)  # type: ignore[arg-type]
        self._factories.append(factory)
        return factory

    def test_factory_requires_explicit_matching_assembly(self) -> None:
        factory = self._factory()
        request = _request(self.assembly)
        with self.assertRaisesRegex(ValueError, "BuiltRun.assembly"):
            factory(request)  # type: ignore[call-arg]
        with self.assertRaises(TypeError):
            factory("bad", self.assembly)  # type: ignore[arg-type]
        with self.assertRaisesRegex(ValueError, "缺少 RunConfig.provenance"):
            factory(
                RunRequest(
                    run_id="missing-prov",
                    config=replace(make_config(max_games=1), provenance=None),
                ),
                self.assembly,
            )
        other = _assembly(self.catalog, trend_weight=1.6)
        with self.assertRaisesRegex(ValueError, "不一致"):
            factory(request, other)

    def test_factory_builds_engine_and_writes_run_journal_on_failed_boot(self) -> None:
        observer = _NoneObserver()
        environment = _FakeEnvironment()
        factory = self._factory(
            observer_builder=lambda: observer,
            environment_builder=lambda _observer: environment,
            write_journal=True,
        )
        request = _request(self.assembly, run_id="run-p7/journal:bad name")
        session = factory(request, self.assembly)
        self.assertIsInstance(session, RealRunSession)
        outcome = session.run()
        self.assertIsNotNone(session.eye_last_error)
        self.assertIs(outcome.status, RunStatus.BLOCKED)
        self.assertIs(outcome.reason, RunEndReason.OBSERVATION_TIMEOUT)
        self.assertEqual(outcome.saved_games, 0)
        self.assertGreaterEqual(observer.calls, 1)
        self.assertEqual(environment.calls, [])  # 未到预检就因无观察被阻断
        self.assertTrue(session.journal_path.is_file())
        self.assertEqual(session.journal_path.name, "run-p7_journal_bad_name.log")
        text = session.journal_path.read_text(encoding="utf-8")
        self.assertIn("status=blocked", text)
        self.assertIn("eye_last_error=抓屏不可用（测试注入）", text)
        self.assertIn("启动时无法确认", text)
        self.assertEqual(self.store.count_games(), 0)
        snapshot = session.snapshot()
        self.assertIs(snapshot.status, RunStatus.BLOCKED)

    def test_factory_journal_can_be_disabled(self) -> None:
        factory = self._factory(
            observer_builder=lambda: _NoneObserver(),
            environment_builder=lambda _observer: _FakeEnvironment(),
            write_journal=False,
        )
        session = factory(_request(self.assembly, run_id="run-no-journal"), self.assembly)
        outcome = session.run()
        self.assertIs(outcome.status, RunStatus.BLOCKED)
        self.assertFalse(session.journal_path.exists())

    def test_factory_uses_supplied_observer_and_respects_stop(self) -> None:
        # 这里只验证工厂返回的会话实现 RunSession 全部方法、stop 幂等转发；
        # 真实整局流程由 live_eye 测试与实机验收覆盖。
        factory = self._factory(
            observer_builder=lambda: _NoneObserver(),
            environment_builder=lambda _observer: _FakeEnvironment(),
            write_journal=False,
        )
        session = factory(_request(self.assembly), self.assembly)
        session.request_stop()
        outcome = session.run()
        self.assertIs(outcome.status, RunStatus.STOPPED)
        self.assertIsInstance(session.events(), tuple)

    def test_factory_paths_must_be_application_paths(self) -> None:
        with self.assertRaises(TypeError):
            RealRunSessionFactory(paths="bad", store=self.store)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            RealRunSessionFactory(
                paths=self.paths, store=self.store, clock_factory="bad"  # type: ignore[arg-type]
            )


if __name__ == "__main__":
    unittest.main()
