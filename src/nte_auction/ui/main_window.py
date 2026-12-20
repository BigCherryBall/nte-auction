"""主窗口：三个一级标签，运行宿主生命周期、轮询转发与跨页导航。

线程规则：所有 Qt 操作、配置构建与 worker 启停都发生在 UI 主线程；只有
``AutoRunWorker`` 的工作线程执行会话。UI 通过 ``poll()`` 拉取不可变快照/事件，
不读取引擎内部可变对象，也不做 OCR/等待。
"""

from __future__ import annotations

import logging

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QSizePolicy,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from nte_auction.app.config_builder import ConfigBuildError, build_run_config
from nte_auction.app.history import HistoryFilterOptions, HistoryService
from nte_auction.app.ids import new_run_id
from nte_auction.app.model_catalog import ModelCatalog
from nte_auction.app.paths import ApplicationPaths
from nte_auction.app.run_worker import AutoRunWorker, WorkerUpdate
from nte_auction.app.version import APP_NAME, APP_VERSION
from nte_auction.common.log import get_logger
from nte_auction.domain.config import RunRequest
from nte_auction.domain.enums import RunStatus, SessionState
from nte_auction.domain.records import RunEvent, RunOutcome, RunSnapshot
from nte_auction.ui.auto_auction_page import AutoAuctionPage
from nte_auction.ui.history_page import HistoryPage
from nte_auction.ui.home_page import HomePage

_LOGGER: logging.Logger = get_logger("ui.main_window")

TAB_HOME: int = 0
TAB_AUTO: int = 1
TAB_HISTORY: int = 2

_TERMINAL_SESSION_STATES: dict[RunStatus, SessionState] = {
    RunStatus.COMPLETED: SessionState.COMPLETED,
    RunStatus.STOPPED: SessionState.STOPPED,
    RunStatus.BLOCKED: SessionState.BLOCKED,
    RunStatus.FAILED: SessionState.FAILED,
}


def _terminal_snapshot_from_outcome(
    outcome: RunOutcome,
    *,
    previous: RunSnapshot | None,
    events: tuple[RunEvent, ...],
) -> RunSnapshot:
    """会话正常返回 outcome 但终态快照缺失/仍 RUNNING 时的只读展示兜底。

    仅用于 UI 展示终态；不写库、不伪装成引擎产出的终态快照。优先保留已有
    snapshot 的回合/局序号，并用 outcome 的状态、结束原因、消息与已保存局数。
    """
    session_state: SessionState = _TERMINAL_SESSION_STATES[outcome.status]
    round_no: int = previous.round_no if previous is not None else 0
    game_index: int = previous.game_index if previous is not None else 0
    event_seq: int = previous.event_seq if previous is not None else 0
    for event in events:
        event_seq = max(event_seq, event.seq)
    return RunSnapshot(
        run_id=outcome.run_id,
        status=outcome.status,
        session_state=session_state,
        round_state=None,
        round_no=round_no,
        game_index=game_index,
        saved_games=outcome.saved_games,
        event_seq=event_seq,
        message=outcome.message,
        end_reason=outcome.reason,
        updated_at=0.0,
    )


class MainWindow(QMainWindow):
    """桌面主窗口；不直接触碰游戏窗口、OCR 或 SQLite 实现。"""

    catalog: ModelCatalog
    worker: AutoRunWorker
    tabs: QTabWidget
    home_page: HomePage
    auto_page: AutoAuctionPage
    history_page: HistoryPage

    _paths: ApplicationPaths
    _history: HistoryService
    _history_options: HistoryFilterOptions
    _timer: QTimer
    _active_run_id: str | None
    _close_when_stopped: bool
    _allow_close: bool

    def __init__(
        self,
        *,
        paths: ApplicationPaths,
        catalog: ModelCatalog,
        history_service: HistoryService,
        history_options: HistoryFilterOptions,
        worker: AutoRunWorker,
        runtime_ready: bool = False,
        app_version: str = APP_VERSION,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        if not isinstance(paths, ApplicationPaths):
            raise TypeError("paths 必须是 ApplicationPaths")
        if not isinstance(catalog, ModelCatalog):
            raise TypeError("catalog 必须是 ModelCatalog")
        if not isinstance(history_service, HistoryService):
            raise TypeError("history_service 必须是 HistoryService")
        if not isinstance(history_options, HistoryFilterOptions):
            raise TypeError("history_options 必须是 HistoryFilterOptions")
        if not isinstance(worker, AutoRunWorker):
            raise TypeError("worker 必须是 AutoRunWorker")
        self._paths = paths
        self.catalog = catalog
        self._history = history_service
        self._history_options = history_options
        self.worker = worker
        self._active_run_id = None
        self._close_when_stopped = False
        self._allow_close = False

        self.setObjectName("main_window")
        self.setWindowTitle(f"{APP_NAME} · 即刻落槌竞拍辅助")
        self.resize(1440, 930)
        self.setMinimumSize(1120, 700)

        root: QWidget = QWidget(self)
        root.setObjectName("appRoot")
        root_layout: QVBoxLayout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        root_layout.addWidget(self._build_header(app_version))

        body: QWidget = QWidget(root)
        body.setObjectName("appBody")
        body_layout: QVBoxLayout = QVBoxLayout(body)
        body_layout.setContentsMargins(22, 14, 22, 12)
        body_layout.setSpacing(7)

        self.tabs = QTabWidget(body)
        self.tabs.setObjectName("mainTabs")
        self.tabs.setDocumentMode(False)
        self.tabs.tabBar().setExpanding(False)
        self.tabs.tabBar().setDrawBase(False)
        self.tabs.tabBar().setUsesScrollButtons(False)
        self.tabs.tabBar().setElideMode(Qt.TextElideMode.ElideNone)
        self.tabs.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )

        self.home_page = HomePage(
            paths=paths,
            catalog=catalog,
            runtime_ready=runtime_ready,
            app_version=app_version,
            parent=self.tabs,
        )
        self.auto_page = AutoAuctionPage(catalog, parent=self.tabs)
        self.history_page = HistoryPage(
            history_service,
            history_options,
            parent=self.tabs,
        )
        self.tabs.addTab(self.home_page, "主界面")
        self.tabs.addTab(self.auto_page, "自动拍卖")
        self.tabs.addTab(self.history_page, "对局数据")
        self.tabs.setCurrentIndex(TAB_HOME)
        body_layout.addWidget(self.tabs, 1)

        footer: QLabel = QLabel(
            "离线桌面端 · 模型参数与资源版本随对局保存 · 运行前请在游戏内核对角色与当前页面"
        )
        footer.setObjectName("appFooter")
        footer.setAlignment(Qt.AlignmentFlag.AlignRight)
        body_layout.addWidget(footer)
        root_layout.addWidget(body, 1)
        self.setCentralWidget(root)

        self._timer = QTimer(self)
        self._timer.setInterval(
            max(50, int(round(self.worker.poll_interval_seconds * 1000.0)))
        )
        self._timer.timeout.connect(self._poll_worker)

        self.home_page.open_auto_requested.connect(self._show_auto)
        self.home_page.open_history_requested.connect(self._show_history)
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.auto_page.start_requested.connect(self._on_start_requested)
        self.auto_page.stop_requested.connect(self._on_stop_requested)

        self.auto_page.set_running_state(False)
        self.auto_page.set_form_error(None)

    # ------------------------------------------------------------------ 外观
    def _build_header(self, app_version: str) -> QFrame:
        header: QFrame = QFrame(self)
        header.setObjectName("appHeader")
        header.setFixedHeight(88)
        layout: QHBoxLayout = QHBoxLayout(header)
        layout.setContentsMargins(28, 16, 28, 16)
        layout.setSpacing(14)

        badge: QLabel = QLabel("拍")
        badge.setObjectName("brandBadge")
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setFixedSize(48, 48)
        layout.addWidget(badge)

        titles: QVBoxLayout = QVBoxLayout()
        titles.setContentsMargins(0, 2, 0, 2)
        titles.setSpacing(2)
        title: QLabel = QLabel(APP_NAME)
        title.setObjectName("brandTitle")
        subtitle: QLabel = QLabel("《异环》即刻落槌竞拍辅助  ·  离线桌面端")
        subtitle.setObjectName("brandSubtitle")
        titles.addWidget(title)
        titles.addWidget(subtitle)
        layout.addLayout(titles)
        layout.addStretch(1)

        version_pill: QLabel = QLabel(f"v{app_version}")
        version_pill.setObjectName("versionPill")
        phase_pill: QLabel = QLabel("P6 · 桌面 UI")
        phase_pill.setObjectName("phasePill")
        layout.addWidget(version_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(phase_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        return header

    # ------------------------------------------------------------------ 导航
    def _show_auto(self) -> None:
        self.tabs.setCurrentIndex(TAB_AUTO)

    def _show_history(self) -> None:
        if self.tabs.currentIndex() == TAB_HISTORY:
            self.history_page.refresh()
        else:
            self.tabs.setCurrentIndex(TAB_HISTORY)

    def _on_tab_changed(self, index: int) -> None:
        if index == TAB_HISTORY:
            self.history_page.refresh()

    # ------------------------------------------------------------------ 启动 / 停止
    def _on_start_requested(self) -> None:
        if self._active_run_id is not None or self.worker.is_running:
            self.auto_page.set_form_error(
                "无法开始：已有运行中的自动拍卖任务，请等待当前任务结束或先停止。"
            )
            return
        self.auto_page.set_form_error(None)
        try:
            draft = self.auto_page.collect_draft()
            built = build_run_config(draft, catalog=self.catalog)
        except ConfigBuildError as exc:
            self.auto_page.set_form_error(f"无法开始：{exc}")
            return
        except ValueError as exc:
            self.auto_page.set_form_error(f"无法开始：{exc}")
            return
        except Exception as exc:  # UI 边界：配置装配的意外错误必须显示而不是崩溃
            _LOGGER.exception("构建运行配置时发生未预期错误")
            self.auto_page.set_form_error(
                f"无法开始：内部错误 {type(exc).__name__}: {exc}"
            )
            return

        confirm_pending: bool = self.auto_page.pending_clear_confirmed()
        request: RunRequest = RunRequest(
            run_id=new_run_id(),
            config=built.config,
            confirm_pending_clear=confirm_pending,
        )
        try:
            started: bool = self.worker.start(request)
        except Exception as exc:
            _LOGGER.exception("提交运行请求失败")
            self.auto_page.set_form_error(
                f"无法开始：提交运行请求失败 {type(exc).__name__}: {exc}"
            )
            return
        if not started:
            self.auto_page.set_form_error(
                "无法开始：运行宿主当前不可用或已有活动任务，请稍后重试。"
            )
            return

        self._active_run_id = request.run_id
        self._close_when_stopped = False
        self.auto_page.clear_launch_flags()
        self.auto_page.set_running_state(True)
        self.auto_page.set_run_feedback(snapshot=None, events=(), error="")
        self._poll_worker()
        if self._active_run_id is not None and not self._timer.isActive():
            self._timer.start()

    def _on_stop_requested(self) -> None:
        if self._active_run_id is None:
            return
        self.auto_page.set_running_state(True, stopping=True)
        accepted: bool = self.worker.request_stop()
        if not accepted:
            # 可能刚结束但定时器尚未轮询；立即读取终态以恢复表单。
            self._poll_worker()

    # ------------------------------------------------------------------ 轮询
    def _poll_worker(self) -> None:
        active_run_id: str | None = self._active_run_id
        if active_run_id is None:
            self._timer.stop()
            return
        try:
            update: WorkerUpdate = self.worker.poll()
        except Exception as exc:
            _LOGGER.exception("轮询自动拍卖运行状态失败")
            self._handle_poll_failure(exc)
            return
        if update.run_id != active_run_id:
            # 启动瞬间工作线程尚未发布属于本次 run 的更新时，保留运行中状态等下次轮询；
            # 旧 run 的迟到更新绝不能污染当前界面。
            return
        events: tuple[RunEvent, ...] = tuple(
            event for event in update.events if event.run_id == active_run_id
        )
        if update.running:
            self.auto_page.set_run_feedback(
                snapshot=update.snapshot,
                events=events,
                error=None,
            )
            return
        self._handle_terminal_update(update, events)

    def _handle_terminal_update(
        self, update: WorkerUpdate, events: tuple[RunEvent, ...]
    ) -> None:
        active_run_id: str | None = self._active_run_id
        self._timer.stop()
        self._active_run_id = None
        snapshot: RunSnapshot | None = update.snapshot
        outcome: RunOutcome | None = update.outcome
        if (
            outcome is not None
            and outcome.run_id == active_run_id
            and outcome.status is not RunStatus.RUNNING
            and (
                snapshot is None
                or snapshot.status is RunStatus.RUNNING
            )
        ):
            # 会话 run() 正常返回了终态 outcome，但 snapshot() 在收尾时读取失败或
            # 仍停在 RUNNING（真实引擎不会，属于模拟/异常会话的边界）。用 outcome
            # 兜底展示终态，避免解锁后显示“待机/运行中”或丢弃已完成信息。
            snapshot = _terminal_snapshot_from_outcome(
                outcome, previous=snapshot, events=events
            )
        error_text: str | None = update.error
        if (
            error_text is None
            and snapshot is not None
            and snapshot.status in (RunStatus.FAILED, RunStatus.BLOCKED)
        ):
            error_text = snapshot.message or None
        self.auto_page.set_run_feedback(
            snapshot=snapshot,
            events=events,
            error=error_text,
        )
        self.auto_page.set_running_state(False)
        self.history_page.refresh()
        if self._close_when_stopped:
            self._close_when_stopped = False
            self._allow_close = True
            self.close()

    def _handle_poll_failure(self, exc: Exception) -> None:
        self._timer.stop()
        self._active_run_id = None
        try:
            self.worker.request_stop()
        except Exception:
            _LOGGER.exception("轮询失败后请求停止出错")
        self.auto_page.set_run_feedback(
            snapshot=None,
            events=(),
            error=f"读取运行状态失败：{type(exc).__name__}: {exc}",
        )
        self.auto_page.set_running_state(False)
        if self._close_when_stopped:
            self._close_when_stopped = False
            self._allow_close = True
            self.close()

    # ------------------------------------------------------------------ 安全关闭
    def closeEvent(self, event: QCloseEvent) -> None:
        """运行中关闭窗口：请求安全停止并在终态后自动关闭，不直接杀线程。"""
        if self._active_run_id is not None and not self._allow_close:
            self._close_when_stopped = True
            self.auto_page.set_running_state(True, stopping=True)
            self.auto_page.set_form_error(
                "正在安全停止自动拍卖：已请求停止，当前动作收尾后窗口将自动关闭。"
                "请勿强制结束进程；未决动作与安全账本由启动安全门保护。"
            )
            accepted: bool = self.worker.request_stop()
            event.ignore()
            if not accepted:
                self._poll_worker()
            return
        self._timer.stop()
        event.accept()
