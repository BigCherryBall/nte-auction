"""P6 主窗口集成：三标签、配置校验、运行宿主轮询、停止、关闭与历史联动。"""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QLabel,
    QPushButton,
    QTableWidget,
)

from nte_auction.app.bootstrap import AppServices, build_services
from nte_auction.app.paths import ApplicationPaths
from nte_auction.app.run_worker import AutoRunWorker, RunSessionFactory
from nte_auction.app.version import APP_VERSION
from nte_auction.domain.enums import (
    EventKind,
    RoundState,
    RunEndReason,
    RunStatus,
    SessionState,
)
from nte_auction.domain.records import RunEvent, RunOutcome, RunSnapshot
from nte_auction.ui.main_window import (
    TAB_AUTO,
    TAB_HISTORY,
    TAB_HOME,
    MainWindow,
)
from tests.app_runtime_test_helpers import (
    FakeRunSession,
    SessionFactoryStub,
    stop_aware_script,
)
from tests.storage_test_helpers import make_settled_record


def _ensure_app() -> QApplication:
    existing: QApplication | None = QApplication.instance()
    if existing is not None:
        return existing
    return QApplication([])


def _wait_for(
    app: QApplication,
    predicate: Callable[[], bool],
    *,
    timeout_seconds: float = 5.0,
) -> bool:
    deadline: float = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    app.processEvents()
    return bool(predicate())


def _label_text(window: MainWindow, name: str) -> str:
    label: QLabel | None = window.auto_page.findChild(QLabel, name)
    if label is None:
        raise AssertionError(f"找不到自动拍卖标签 {name}")
    return label.text()


def _auto_button(window: MainWindow, name: str) -> QPushButton:
    button: QPushButton | None = window.auto_page.findChild(QPushButton, name)
    if button is None:
        raise AssertionError(f"找不到自动拍卖按钮 {name}")
    return button


def _assistant_combo(window: MainWindow) -> QComboBox:
    combo: QComboBox | None = window.auto_page.findChild(
        QComboBox, "assistant_combo"
    )
    if combo is None:
        raise AssertionError("找不到角色下拉框")
    return combo


def _select_role(window: MainWindow) -> None:
    combo: QComboBox = _assistant_combo(window)
    combo.setCurrentIndex(1)
    if combo.currentIndex() < 0:
        raise AssertionError("角色下拉框没有可选角色")


class _OutcomeOnlySession:
    """run() 正常返回终态 outcome，但收尾时 snapshot() 抛错；用于验证 UI 兜底。"""

    _run_id: str
    _lock: threading.Lock
    _finished: bool
    _events: list[RunEvent]
    _snapshot: RunSnapshot

    def __init__(self, run_id: str) -> None:
        self._run_id = run_id
        self._lock = threading.Lock()
        self._finished = False
        self._events = []
        self._snapshot = RunSnapshot(
            run_id=run_id,
            status=RunStatus.RUNNING,
            session_state=SessionState.IN_GAME,
            round_state=RoundState.BIDDING,
            round_no=2,
            game_index=1,
            saved_games=0,
            event_seq=1,
            message="运行中",
            end_reason=RunEndReason.NONE,
            updated_at=1.0,
        )

    def run(self) -> RunOutcome:
        with self._lock:
            self._events.append(
                RunEvent(
                    run_id=self._run_id,
                    seq=1,
                    at=1.0,
                    kind=EventKind.STATE_CHANGED,
                    message="运行中",
                    session_state=SessionState.IN_GAME,
                    round_state=RoundState.BIDDING,
                    round_no=2,
                )
            )
            self._events.append(
                RunEvent(
                    run_id=self._run_id,
                    seq=2,
                    at=2.0,
                    kind=EventKind.STATE_CHANGED,
                    message="仅 outcome 返回完成",
                    session_state=SessionState.COMPLETED,
                    round_state=None,
                    round_no=2,
                )
            )
            self._finished = True
        return RunOutcome(
            run_id=self._run_id,
            status=RunStatus.COMPLETED,
            reason=RunEndReason.MAX_GAMES_REACHED,
            message="仅 outcome 返回完成",
            saved_games=2,
        )

    def snapshot(self) -> RunSnapshot:
        with self._lock:
            if self._finished:
                raise RuntimeError("终态 snapshot 读取失败")
            return self._snapshot

    def events(self) -> tuple[RunEvent, ...]:
        with self._lock:
            return tuple(self._events)

    def request_stop(self) -> None:
        pass


class MainWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app: QApplication = _ensure_app()

    def setUp(self) -> None:
        self.tmp: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.services: AppServices = build_services(
            ApplicationPaths.for_runtime_dir(Path(self.tmp.name))
        )
        self._workers: list[AutoRunWorker] = []
        self._windows: list[MainWindow] = []

    def tearDown(self) -> None:
        for window in self._windows:
            if window.isVisible():
                window.close()
        deadline: float = time.monotonic() + 2.0
        while time.monotonic() < deadline and any(
            worker.is_running for worker in self._workers
        ):
            self.app.processEvents()
            time.sleep(0.01)
        for worker in self._workers:
            worker.close(timeout=2.0)
        for window in self._windows:
            window.deleteLater()
        self.app.processEvents()
        self.services.close()
        self.tmp.cleanup()

    def _new_window(
        self, session_factory: RunSessionFactory | None = None
    ) -> MainWindow:
        worker: AutoRunWorker = AutoRunWorker(session_factory)
        window: MainWindow = MainWindow(
            paths=self.services.paths,
            catalog=self.services.catalog,
            history_service=self.services.history,
            history_options=self.services.history_options,
            worker=worker,
        )
        self._workers.append(worker)
        self._windows.append(window)
        return window

    def test_three_tabs_home_navigation_and_initial_controls(self) -> None:
        window: MainWindow = self._new_window()
        self.assertEqual(window.tabs.count(), 3)
        self.assertEqual(
            [window.tabs.tabText(index) for index in range(3)],
            ["主界面", "自动拍卖", "对局数据"],
        )
        self.assertEqual(window.tabs.currentIndex(), TAB_HOME)
        self.assertEqual(window.home_page.objectName(), "home_page")
        self.assertEqual(window.auto_page.objectName(), "auto_page")
        self.assertEqual(window.history_page.objectName(), "history_page")
        self.assertEqual(window.worker.thread_name, "nte-auction-runner")
        version_pill: QLabel | None = window.findChild(QLabel, "versionPill")
        self.assertIsNotNone(version_pill)
        if version_pill is not None:
            self.assertEqual(version_pill.text(), f"v{APP_VERSION}")
        self.assertTrue(_auto_button(window, "auto_start_button").isEnabled())
        self.assertFalse(_auto_button(window, "auto_stop_button").isEnabled())
        self.assertIn("待机", _label_text(window, "auto_status_label"))

        window.home_page.open_auto_button.click()
        self.assertEqual(window.tabs.currentIndex(), TAB_AUTO)
        window.home_page.open_history_button.click()
        self.assertEqual(window.tabs.currentIndex(), TAB_HISTORY)
        window.tabs.setCurrentIndex(TAB_HOME)
        self.assertEqual(window.tabs.currentIndex(), TAB_HOME)

    def test_missing_role_validation_error_does_not_start_worker(self) -> None:
        window: MainWindow = self._new_window()
        window.show()
        _auto_button(window, "auto_start_button").click()
        self.app.processEvents()
        error_text: str = _label_text(window, "auto_error_label")
        self.assertIn("无法开始", error_text)
        self.assertTrue("角色" in error_text or "assistant" in error_text)
        self.assertIsNone(window.worker.current_run_id)
        self.assertFalse(window.worker.is_running)
        self.assertTrue(_auto_button(window, "auto_start_button").isEnabled())
        self.assertEqual(window.tabs.currentIndex(), TAB_HOME)

    def test_unavailable_p6_runtime_reports_blocker_without_game_input(self) -> None:
        window: MainWindow = self._new_window()
        window.show()
        _select_role(window)
        _auto_button(window, "auto_start_button").click()
        settled: bool = _wait_for(
            self.app,
            lambda: (
                not window.worker.is_running
                and _auto_button(window, "auto_start_button").isEnabled()
                and window.worker.current_run_id is not None
                and bool(_label_text(window, "auto_error_label").strip())
            ),
        )
        self.assertTrue(settled, "未接线状态应在短时间内给出错误并恢复表单")
        error_text: str = _label_text(window, "auto_error_label")
        self.assertIn("自动拍卖会话未装配", error_text)
        self.assertIn("未向游戏发送任何输入", error_text)
        self.assertIn("失败", _label_text(window, "auto_status_label"))
        self.assertTrue(_assistant_combo(window).isEnabled())
        self.assertTrue(_auto_button(window, "auto_start_button").isEnabled())
        self.assertFalse(_auto_button(window, "auto_stop_button").isEnabled())

    def test_start_locks_form_stop_requests_checkpoint_and_restores_idle(self) -> None:
        factory: SessionFactoryStub = SessionFactoryStub(
            builder=lambda request: FakeRunSession(
                request.run_id, stop_aware_script
            )
        )
        window: MainWindow = self._new_window(factory)
        window.show()
        _select_role(window)
        _auto_button(window, "auto_start_button").click()
        running: bool = _wait_for(
            self.app,
            lambda: (
                bool(factory.returned)
                and window.worker.is_running
                and not _auto_button(window, "auto_start_button").isEnabled()
                and _auto_button(window, "auto_stop_button").isEnabled()
                and "运行中" in _label_text(window, "auto_status_label")
                and "运行中" in _label_text(window, "auto_last_event_label")
            ),
        )
        self.assertTrue(running, "点击开始后应进入运行中并锁定表单")
        self.assertEqual(len(factory.requests), 1)
        self.assertFalse(_assistant_combo(window).isEnabled())
        self.assertIn("运行中", _label_text(window, "auto_last_event_label"))

        _auto_button(window, "auto_stop_button").click()
        self.app.processEvents()
        self.assertFalse(_auto_button(window, "auto_stop_button").isEnabled())
        stopped: bool = _wait_for(
            self.app,
            lambda: (
                not window.worker.is_running
                and _auto_button(window, "auto_start_button").isEnabled()
                and "已停止" in _label_text(window, "auto_status_label")
            ),
        )
        self.assertTrue(stopped, "停止应在检查点结束后恢复待机按钮与表单")
        self.assertTrue(_assistant_combo(window).isEnabled())
        self.assertTrue(_auto_button(window, "auto_stop_button").text() == "停止")
        session: FakeRunSession = factory.returned[0]
        self.assertGreaterEqual(session.stop_call_count, 1)
        self.assertEqual(len(factory.requests), 1)

    def test_duplicate_start_reports_error_without_starting_second_request(self) -> None:
        factory: SessionFactoryStub = SessionFactoryStub(
            builder=lambda request: FakeRunSession(
                request.run_id, stop_aware_script
            )
        )
        window: MainWindow = self._new_window(factory)
        window.show()
        _select_role(window)
        _auto_button(window, "auto_start_button").click()
        self.assertTrue(
            _wait_for(
                self.app,
                lambda: bool(factory.returned) and window.worker.is_running,
            )
        )
        # 启动按钮在运行中禁用；这里直接发出启动信号模拟第二次尝试。
        window.auto_page.start_requested.emit()
        self.app.processEvents()
        self.assertEqual(
            _label_text(window, "auto_error_label"),
            "无法开始：已有运行中的任务。",
        )
        self.assertEqual(len(factory.requests), 1)
        self.assertTrue(window.worker.is_running)
        _auto_button(window, "auto_stop_button").click()
        self.assertTrue(_wait_for(self.app, lambda: not window.worker.is_running))

    def test_completed_run_refreshes_history_table_and_saved_count(self) -> None:
        store = self.services.store

        def script(session: FakeRunSession) -> RunOutcome:
            session.emit(
                "正在保存对局",
                kind=EventKind.STATE_CHANGED,
                session_state=SessionState.PERSIST_GAME,
                round_no=2,
            )
            result = store.save_game(
                make_settled_record(
                    game_id="game-shell-refresh", run_id=session.run_id
                )
            )
            if not result.ok:
                raise RuntimeError(result.error)
            session.emit(
                "对局已保存",
                kind=EventKind.GAME_SAVED,
                session_state=SessionState.RETURN_HOME,
                round_no=2,
            )
            return session.finish(
                RunStatus.COMPLETED,
                RunEndReason.MAX_GAMES_REACHED,
                "假会话正常完成",
                saved_games=1,
            )

        factory: SessionFactoryStub = SessionFactoryStub(
            builder=lambda request: FakeRunSession(request.run_id, script)
        )
        window: MainWindow = self._new_window(factory)
        window.show()
        self.assertEqual(
            window.history_page.findChild(QTableWidget, "table").rowCount(), 0
        )
        _select_role(window)
        _auto_button(window, "auto_start_button").click()
        done: bool = _wait_for(
            self.app,
            lambda: (
                not window.worker.is_running
                and _auto_button(window, "auto_start_button").isEnabled()
                and "已完成" in _label_text(window, "auto_status_label")
                and window.history_page.findChild(QTableWidget, "table").rowCount()
                == 1
            ),
        )
        self.assertTrue(done, "正常完成应显示已完成、恢复表单并刷新对局数据列表")
        self.assertIn("1", _label_text(window, "auto_saved_label"))
        table: QTableWidget = window.history_page.findChild(QTableWidget, "table")
        self.assertEqual(table.rowCount(), 1)
        row_text: str = " ".join(
            table.item(0, column).text()
            for column in range(table.columnCount())
            if table.item(0, column) is not None
        )
        self.assertIn("他人获胜", row_text)
        self.assertIn("完成", _label_text(window, "auto_last_event_label"))
        self.assertTrue(
            _wait_for(
                self.app,
                lambda: window.worker.current_run_id == factory.requests[0].run_id,
            )
        )
        self.assertEqual(len(factory.requests), 1)

    def test_pending_clear_confirmation_is_one_shot(self) -> None:
        factory: SessionFactoryStub = SessionFactoryStub(
            builder=lambda request: FakeRunSession(
                request.run_id, stop_aware_script
            )
        )
        window: MainWindow = self._new_window(factory)
        window.show()
        checkbox: QCheckBox | None = window.auto_page.findChild(
            QCheckBox, "auto_pending_clear_checkbox"
        )
        self.assertIsNotNone(checkbox)
        if checkbox is None:
            self.fail("找不到启动确认复选框")
        self.assertFalse(checkbox.isChecked())
        checkbox.setChecked(True)
        _select_role(window)
        _auto_button(window, "auto_start_button").click()
        self.assertTrue(
            _wait_for(
                self.app,
                lambda: bool(factory.requests) and window.worker.is_running,
            )
        )
        self.assertTrue(factory.requests[0].confirm_pending_clear)
        self.assertFalse(checkbox.isChecked())
        _auto_button(window, "auto_stop_button").click()
        self.assertTrue(
            _wait_for(self.app, lambda: not window.worker.is_running)
        )

    def test_close_while_running_requests_safe_stop_then_closes(self) -> None:
        release_checkpoint: threading.Event = threading.Event()

        def script(session: FakeRunSession) -> RunOutcome:
            session.emit("运行中")
            if not session.stop_requested.wait(5.0):
                return session.finish(
                    RunStatus.FAILED,
                    RunEndReason.INTERNAL_ERROR,
                    "未收到停止请求",
                )
            if not release_checkpoint.wait(5.0):
                return session.finish(
                    RunStatus.FAILED,
                    RunEndReason.INTERNAL_ERROR,
                    "未到达安全检查点",
                )
            session.emit("已到安全检查点")
            return session.finish(
                RunStatus.STOPPED, RunEndReason.USER_STOPPED, "已请求停止"
            )

        factory: SessionFactoryStub = SessionFactoryStub(
            builder=lambda request: FakeRunSession(request.run_id, script)
        )
        window: MainWindow = self._new_window(factory)
        window.show()
        _select_role(window)
        _auto_button(window, "auto_start_button").click()
        self.assertTrue(
            _wait_for(
                self.app,
                lambda: (
                    bool(factory.returned)
                    and window.worker.is_running
                    and "运行中" in _label_text(window, "auto_status_label")
                ),
            )
        )
        window.close()
        self.app.processEvents()
        self.assertTrue(window.isVisible())
        self.assertTrue(window.worker.is_running)
        self.assertIn("正在停止", _label_text(window, "auto_error_label"))
        release_checkpoint.set()
        closed: bool = _wait_for(
            self.app,
            lambda: not window.isVisible() and not window.worker.is_running,
        )
        self.assertTrue(closed, "运行中关闭应待安全检查点结束后自动关闭")
        self.assertGreaterEqual(factory.returned[0].stop_call_count, 1)
        self.assertEqual(len(factory.requests), 1)

    def test_close_when_idle_accepts_without_stopping_anything(self) -> None:
        window: MainWindow = self._new_window()
        window.show()
        self.app.processEvents()
        self.assertTrue(window.close())
        self.app.processEvents()
        self.assertFalse(window.isVisible())
        self.assertIsNone(window.worker.current_run_id)

    def test_terminal_outcome_used_when_final_snapshot_is_unavailable(self) -> None:
        factory: SessionFactoryStub = SessionFactoryStub(
            builder=lambda request: _OutcomeOnlySession(request.run_id)
        )
        window: MainWindow = self._new_window(factory)
        window.show()
        _select_role(window)
        _auto_button(window, "auto_start_button").click()
        done: bool = _wait_for(
            self.app,
            lambda: (
                not window.worker.is_running
                and _auto_button(window, "auto_start_button").isEnabled()
                and "已完成" in _label_text(window, "auto_status_label")
            ),
        )
        self.assertTrue(done, "outcome 终态应在缺少终态快照时兜底显示已完成")
        self.assertNotIn("待机", _label_text(window, "auto_status_label"))
        self.assertEqual(_label_text(window, "auto_saved_label"), "2")
        self.assertIn("最多连续局数", _label_text(window, "auto_end_reason_label"))
        self.assertIn("仅 outcome 返回完成", _label_text(window, "auto_last_event_label"))
        self.assertEqual(_label_text(window, "auto_error_label"), "")


if __name__ == "__main__":
    unittest.main()
