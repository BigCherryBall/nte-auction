"""P7 桌面运行接线：聚焦门、BuiltRun.assembly 透传与最小化/恢复的离屏测试。"""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QPushButton

from nte_auction.app.assembly import ModelAssembly
from nte_auction.app.bootstrap import AppServices, build_services
from nte_auction.app.paths import ApplicationPaths
from nte_auction.app.run_worker import AutoRunWorker, RunSession
from nte_auction.domain.config import RunRequest
from nte_auction.ui.main_window import MainWindow
from tests.app_runtime_test_helpers import FakeRunSession, stop_aware_script


def _ensure_app() -> QApplication:
    existing = QApplication.instance()
    return existing if existing is not None else QApplication([])


def _wait_for(
    app: QApplication,
    predicate: Callable[[], bool],
    *,
    timeout_seconds: float = 5.0,
) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


def _button(window: MainWindow, name: str) -> QPushButton:
    button = window.auto_page.findChild(QPushButton, name)
    if button is None:
        raise AssertionError(f"找不到按钮 {name}")
    return button


def _label(window: MainWindow, name: str) -> str:
    label = window.auto_page.findChild(QLabel, name)
    if label is None:
        raise AssertionError(f"找不到标签 {name}")
    return label.text()


def _select_role(window: MainWindow) -> None:
    combo = window.auto_page.findChild(QComboBox, "assistant_combo")
    if combo is None:
        raise AssertionError("找不到角色下拉框")
    combo.setCurrentIndex(1)
    if combo.currentIndex() < 0:
        raise AssertionError("角色下拉框没有可选项")


class _RecordingFactory:
    """接受 P7 (request, assembly) 并记录；可编排会话脚本。"""

    def __init__(
        self,
        calls: list[str],
        *,
        script: Callable[[FakeRunSession], object] | None = None,
    ) -> None:
        self.calls = calls
        self.requests: list[RunRequest] = []
        self.assemblies: list[ModelAssembly | None] = []
        self._script = script
        self.returned: list[FakeRunSession] = []

    def __call__(
        self, request: RunRequest, assembly: ModelAssembly | None = None
    ) -> RunSession:
        self.calls.append("factory")
        self.requests.append(request)
        self.assemblies.append(assembly)
        session = FakeRunSession(request.run_id, self._script)
        self.returned.append(session)
        return session


class MainWindowRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app: QApplication = _ensure_app()

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.services: AppServices = build_services(
            ApplicationPaths.for_runtime_dir(Path(self.tmp.name))
        )
        self.workers: list[AutoRunWorker] = []
        self.windows: list[MainWindow] = []

    def tearDown(self) -> None:
        for window in self.windows:
            if window.isVisible():
                window.close()
        for worker in self.workers:
            worker.close(timeout=2.0)
        for window in self.windows:
            window.deleteLater()
        self.app.processEvents()
        self.services.close()
        self.tmp.cleanup()

    def _window(
        self,
        factory: _RecordingFactory,
        *,
        focus_game: Callable[[], str | None] | None,
        minimize_while_running: bool = False,
    ) -> MainWindow:
        worker = AutoRunWorker(factory)
        self.workers.append(worker)
        window = MainWindow(
            paths=self.services.paths,
            catalog=self.services.catalog,
            history_service=self.services.history,
            history_options=self.services.history_options,
            worker=worker,
            runtime_ready=True,
            focus_game=focus_game,
            minimize_while_running=minimize_while_running,
        )
        self.windows.append(window)
        return window

    def test_start_focuses_before_worker_and_passes_exact_built_assembly(self) -> None:
        events: list[str] = []
        factory = _RecordingFactory(events)

        def focus() -> str | None:
            events.append("focus")
            return None

        window = self._window(factory, focus_game=focus)
        window.show()
        _select_role(window)
        self.assertEqual(window.tabs.currentIndex(), 0)
        _button(window, "auto_start_button").click()
        done = _wait_for(
            self.app,
            lambda: (
                len(factory.requests) == 1
                and not window.worker.is_running
                and window.worker.current_run_id == factory.requests[0].run_id
                and _button(window, "auto_start_button").isEnabled()
            ),
        )
        self.assertTrue(done)
        self.assertEqual(events, ["focus", "factory"])
        self.assertEqual(len(factory.assemblies), 1)
        assembly = factory.assemblies[0]
        self.assertIsNotNone(assembly)
        request = factory.requests[0]
        self.assertIsNotNone(request.config.provenance)
        if assembly is not None:
            self.assertEqual(assembly.provenance, request.config.provenance)
            self.assertIsNotNone(assembly.valuation_model)
            self.assertIsNotNone(assembly.bidding_model)
        self.assertIn("已完成", _label(window, "auto_status_label"))
        self.assertNotIn("无法开始", _label(window, "auto_error_label"))

    def test_focus_error_blocks_start_and_never_calls_worker_or_factory(self) -> None:
        calls: list[str] = []
        factory = _RecordingFactory(calls)
        window = self._window(
            factory, focus_game=lambda: "游戏窗口不在前台，请手动 Alt+Tab"
        )
        window.show()
        _select_role(window)
        _button(window, "auto_start_button").click()
        self.app.processEvents()
        error = _label(window, "auto_error_label")
        self.assertIn("无法开始", error)
        self.assertIn("Alt+Tab", error)
        self.assertIsNone(window.worker.current_run_id)
        self.assertFalse(window.worker.is_running)
        self.assertEqual(factory.requests, [])
        self.assertEqual(calls, [])
        self.assertTrue(_button(window, "auto_start_button").isEnabled())

    def test_focus_exception_becomes_form_error_without_start(self) -> None:
        calls: list[str] = []
        factory = _RecordingFactory(calls)

        def broken_focus() -> str | None:
            raise RuntimeError("focus exploded")

        window = self._window(factory, focus_game=broken_focus)
        window.show()
        _select_role(window)
        _button(window, "auto_start_button").click()
        self.app.processEvents()
        error = _label(window, "auto_error_label")
        self.assertIn("无法开始", error)
        self.assertIn("切换游戏窗口失败", error)
        self.assertIn("focus exploded", error)
        self.assertEqual(factory.requests, [])
        self.assertFalse(window.worker.is_running)

    def test_window_minimizes_during_run_and_restores_after_safe_stop(self) -> None:
        calls: list[str] = []
        factory = _RecordingFactory(calls, script=stop_aware_script)
        window = self._window(
            factory,
            focus_game=lambda: None,
            minimize_while_running=True,
        )
        window.show()
        self.app.processEvents()
        _select_role(window)
        _button(window, "auto_start_button").click()
        running = _wait_for(
            self.app,
            lambda: (
                len(factory.returned) == 1
                and window.worker.is_running
                and _button(window, "auto_stop_button").isEnabled()
            ),
        )
        self.assertTrue(running)
        self.assertTrue(window.isMinimized(), "真实运行时应最小化主窗口让出前台")
        _button(window, "auto_stop_button").click()
        restored = _wait_for(
            self.app,
            lambda: (
                not window.worker.is_running
                and _button(window, "auto_start_button").isEnabled()
                and not window.isMinimized()
            ),
        )
        self.assertTrue(restored, "终态后主窗口应恢复显示")
        self.assertIn("已停止", _label(window, "auto_status_label"))

    def test_terminal_run_restores_minimized_window_when_session_fails(self) -> None:
        calls: list[str] = []

        def fail_script(session: FakeRunSession) -> object:
            from nte_auction.domain.enums import RunEndReason, RunStatus

            session.emit("运行失败")
            return session.finish(
                RunStatus.FAILED, RunEndReason.INTERNAL_ERROR, "假失败"
            )

        factory = _RecordingFactory(calls, script=fail_script)
        window = self._window(
            factory,
            focus_game=lambda: None,
            minimize_while_running=True,
        )
        window.show()
        self.app.processEvents()
        _select_role(window)
        _button(window, "auto_start_button").click()
        restored = _wait_for(
            self.app,
            lambda: (
                not window.worker.is_running
                and _button(window, "auto_start_button").isEnabled()
                and not window.isMinimized()
            ),
        )
        self.assertTrue(restored)

    def test_no_focus_callback_keeps_old_embedding_behavior(self) -> None:
        calls: list[str] = []
        factory = _RecordingFactory(calls)
        window = self._window(factory, focus_game=None)
        window.show()
        _select_role(window)
        _button(window, "auto_start_button").click()
        done = _wait_for(self.app, lambda: len(factory.requests) == 1)
        self.assertTrue(done)
        self.assertFalse(window.isMinimized())
        self.assertEqual(calls, ["factory"])


if __name__ == "__main__":
    unittest.main()
