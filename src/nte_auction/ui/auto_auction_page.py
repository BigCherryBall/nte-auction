"""“自动拍卖”页：完整配置表单、动态联动、运行状态展示与开始/停止信号。

页面只负责表单/展示：
- 不创建 QThread / worker，不调用模型、存储或游戏；
- 点击“开始自动拍卖”只发 ``start_requested``，点击“停止”只发 ``stop_requested``；
- 不调用 ``build_run_config``：``collect_draft`` 返回 ``RunConfigDraft`` 草稿，
  由 MainWindow 构建、校验并捕获 ``ConfigBuildError`` / ``ValueError``；
- 运行生命周期由 MainWindow 通过 ``set_running_state`` / ``set_run_feedback`` /
  ``set_form_error`` 转发给页面。

MainWindow 集成顺序（已与 lead 对齐）：
1. 点击开始 → ``collect_draft()`` / ``build_run_config(...)``（MainWindow 做）；
2. 启动成功 → ``clear_launch_flags()`` → ``set_running_state(True)`` →
   ``set_run_feedback(snapshot=None, events=(), error="")`` → 轮询；
3. 运行中 → 每个新事件批 ``set_run_feedback(snapshot=..., events=..., error=None)``；
   请求停止 → ``set_running_state(True, stopping=True)``；
4. 终态 → ``set_run_feedback(终态 snapshot, events, error=...)`` →
   ``set_running_state(False)``（恢复表单、按钮与置灰联动）。

状态展示口径：
- ``status_label`` 是纯中文运行状态：待机 / 运行中 / 正在停止… / 已完成 /
  已停止 / 已阻断 / 失败 / 启动失败；
- 状态优先级：终态快照 > 本轮显式运行错误 > 正在停止 > RUNNING 快照 / 运行标记；
- ``snapshot=None`` 且 ``error`` 为 None 或 "" 时：若在运行中则显示“运行中”
  （启动中/轮询尚未拿到首帧），不会仍显示“待机”；
- ``set_running_state(True, stopping=True)`` 后状态区显示“正在停止…”，之后收到
  终态快照仍显示最终状态；
- ``error=None`` 的 ``set_run_feedback`` 不会清空先前错误；``error=""`` 明确清除；
  ``set_form_error(None)`` 也清除错误（MainWindow 在开始前调用）。
"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt, Signal, SignalInstance
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from nte_auction.app.budget import SpecialBudgetItem, special_budget_items
from nte_auction.app.config_builder import (
    BiddingSettingsDraft,
    RunConfigDraft,
    SpecialItemBudget,
)
from nte_auction.app.model_catalog import (
    BiddingModelInfo,
    ModelCatalog,
    ValuationConfigOption,
    ValuationModelInfo,
)
from nte_auction.domain.config import InstrumentPolicy, no_instrument
from nte_auction.domain.enums import (
    EventKind,
    ExitStrategy,
    InstrumentGroup,
    InstrumentId,
    RoundState,
    RunEndReason,
    RunStatus,
    SessionState,
    Venue,
)
from nte_auction.domain.records import RunEvent, RunSnapshot
from nte_auction.models.bidding import AssistantRole
from nte_auction.ui.auto_widgets import (
    HELP_BIDDING_MODEL,
    HELP_BUDGET_OFFSET,
    HELP_BUDGET_RATIO,
    HELP_REPORT_CHECK,
    HELP_SPECIAL_BUDGET,
    HELP_VALUATION_MODEL,
    AutoFormError,
    CollapsibleSection,
    HelpIcon,
    RoundPolicyPanel,
    WrappingLabel,
)
from nte_auction.ui.wheel_guard import ensure_wheel_guard

# 默认选中项保持 P6 的“高级泛用仪器组”；下拉选项顺序仍按 JSON 官方清单（初级→至尊）。
DEFAULT_INSTRUMENT_GROUP: InstrumentGroup = InstrumentGroup.GENERAL_ADVANCED

# ─────────────────────────────────────────────────────────────────────────────
# 枚举 → 中文展示（全部成员必须覆盖；状态区与测试都直接使用这些函数）
# ─────────────────────────────────────────────────────────────────────────────

RUN_STATUS_TEXT: dict[RunStatus, str] = {
    RunStatus.RUNNING: "运行中",
    RunStatus.COMPLETED: "已完成",
    RunStatus.STOPPED: "已停止",
    RunStatus.BLOCKED: "已阻断",
    RunStatus.FAILED: "失败",
}

SESSION_STATE_TEXT: dict[SessionState, str] = {
    SessionState.BOOT: "启动",
    SessionState.PREFLIGHT: "预检",
    SessionState.ENSURE_AUCTION_HOME: "返回主页",
    SessionState.PREPARE_SETUP: "准备开局",
    SessionState.START_GAME: "开始对局",
    SessionState.IN_GAME: "对局中",
    SessionState.SETTLEMENT: "结算中",
    SessionState.PERSIST_GAME: "保存对局",
    SessionState.RETURN_HOME: "返回主页",
    SessionState.STOPPED: "已停止",
    SessionState.BLOCKED: "已阻断",
    SessionState.FAILED: "失败",
    SessionState.COMPLETED: "已完成",
}

ROUND_STATE_TEXT: dict[RoundState, str] = {
    RoundState.ROUND_SYNC: "同步画面",
    RoundState.INSTRUMENT_DECIDE: "道具决策",
    RoundState.INSTRUMENT_APPLY: "使用道具",
    RoundState.COLLECT_FINAL: "采集快照",
    RoundState.VALUATION: "估价",
    RoundState.REPORT_CHECK: "举报核查",
    RoundState.BIDDING: "出价决策",
    RoundState.EXIT_GATE: "退出判定",
    RoundState.EXIT_APPLY: "执行退出",
    RoundState.BID_PLAN: "出价计划",
    RoundState.ENTER_AMOUNT: "输入金额",
    RoundState.VERIFY_AMOUNT: "核对金额",
    RoundState.SUBMIT_BID: "提交出价",
    RoundState.WAIT_RESULT: "等待结果",
}

RUN_END_REASON_TEXT: dict[RunEndReason, str] = {
    RunEndReason.NONE: "—",
    RunEndReason.MAX_GAMES_REACHED: "达到最多连续局数",
    RunEndReason.USER_STOPPED: "用户请求停止",
    RunEndReason.USER_STOPPED_ACTIVE_ROUND: "回合中停止",
    RunEndReason.PENDING_ACTIONS_BLOCKED: "上次未完成动作阻断",
    RunEndReason.ACTIVE_ROUND_BLOCKED: "活跃回合阻断",
    RunEndReason.PREFLIGHT_FAILED: "预检失败",
    RunEndReason.NAVIGATION_FAILED: "导航失败",
    RunEndReason.OBSERVATION_TIMEOUT: "识图超时",
    RunEndReason.UNEXPECTED_PAGE: "页面异常",
    RunEndReason.ROUND_SEQUENCE_VIOLATION: "回合顺序异常",
    RunEndReason.ROLE_MISMATCH: "角色不符",
    RunEndReason.SETUP_FAILED: "准备失败",
    RunEndReason.START_GAME_FAILED: "开始对局失败",
    RunEndReason.VALUATION_FAILED: "估价失败",
    RunEndReason.VALUATION_NOT_RELIABLE: "估价不可靠",
    RunEndReason.BIDDING_FAILED: "出价失败",
    RunEndReason.BID_GATE_REJECTED: "出价被拒绝",
    RunEndReason.AMOUNT_VERIFY_FAILED: "金额核对失败",
    RunEndReason.BID_NOT_SENT: "出价未送出",
    RunEndReason.BID_NOT_CONFIRMED: "出价未确认",
    RunEndReason.SAVE_FAILED: "保存失败",
    RunEndReason.EXIT_NOT_CONFIRMED: "退出未确认",
    RunEndReason.REPORT_CHECK_FAILED: "举报失败",
    RunEndReason.LEDGER_FAILED: "动作记录失败",
    RunEndReason.SELF_ALREADY_EXITED: "已退出对局",
    RunEndReason.INTERNAL_ERROR: "内部错误",
}

IDLE_STATUS: str = "待机"
STOPPING_STATUS: str = "正在停止…"
NO_EVENT_TEXT: str = "—"

# 下拉项显示（枚举值 + 中文；顺序来自枚举定义顺序）。
_EXIT_STRATEGY_LABELS: tuple[tuple[ExitStrategy, str], ...] = (
    (ExitStrategy.NEVER, "始终不退出"),
    (ExitStrategy.MODEL_SUGGESTION, "信任模型建议"),
    (ExitStrategy.THRESHOLD_PER_ROUND, "按回合系统估价阈值"),
)

_GROUP_HINT_REMOVED: str = "已移除：{names}"


def run_status_text(status: RunStatus) -> str:
    """``RunStatus`` → 中文运行状态。"""
    return RUN_STATUS_TEXT[status]


def session_state_text(state: SessionState) -> str:
    """``SessionState`` → 中文阶段名。"""
    return SESSION_STATE_TEXT[state]


def round_state_text(state: RoundState) -> str:
    """``RoundState`` → 中文回合阶段名。"""
    return ROUND_STATE_TEXT[state]


def run_end_reason_text(reason: RunEndReason) -> str:
    """``RunEndReason`` → 中文结束原因（``NONE`` 显示为“—”）。"""
    return RUN_END_REASON_TEXT[reason]


def describe_phase(session: SessionState, round_state: RoundState | None) -> str:
    """阶段展示：会话阶段；若处于回合内，追加回合阶段（用“·”分隔）。"""
    base: str = session_state_text(session)
    if round_state is None:
        return base
    return f"{base} · {round_state_text(round_state)}"


def _last_meaningful_event_message(events: Sequence[RunEvent]) -> str | None:
    """本批新事件里最后一条 message 非空的事件消息（无则 None）。"""
    result: str | None = None
    for event in events:
        text: str = event.message.strip()
        if text:
            result = text
    return result


def _last_error_event_message(events: Sequence[RunEvent]) -> str | None:
    """本批新事件里最后一条 ``EventKind.ERROR`` 的非空消息（无则 None）。"""
    result: str | None = None
    for event in events:
        if event.kind is EventKind.ERROR:
            text: str = event.message.strip()
            if text:
                result = text
    return result


def _make_caption(text: str, object_name: str, parent: QWidget) -> QLabel:
    label: QLabel = QLabel(text, parent)
    label.setObjectName(object_name)
    label.setProperty("role", "hint")
    return label


def _make_int_spin(
    parent: QWidget,
    *,
    object_name: str,
    minimum: int,
    maximum: int,
    value: int,
    accessible_name: str,
    single_step: int = 1,
    suffix: str = "",
    group_separator: bool = False,
    minimum_width: int = 120,
) -> QSpinBox:
    spin: QSpinBox = QSpinBox(parent)
    spin.setObjectName(object_name)
    spin.setAccessibleName(accessible_name)
    spin.setRange(minimum, maximum)
    spin.setSingleStep(single_step)
    spin.setValue(value)
    spin.setMinimumWidth(minimum_width)
    if suffix:
        spin.setSuffix(suffix)
    if group_separator:
        spin.setGroupSeparatorShown(True)
    return spin


def _make_float_spin(
    parent: QWidget,
    *,
    object_name: str,
    minimum: float,
    maximum: float,
    value: float,
    decimals: int,
    single_step: float,
    accessible_name: str,
    suffix: str = "",
    minimum_width: int = 120,
) -> QDoubleSpinBox:
    spin: QDoubleSpinBox = QDoubleSpinBox(parent)
    spin.setObjectName(object_name)
    spin.setAccessibleName(accessible_name)
    spin.setDecimals(decimals)
    spin.setRange(minimum, maximum)
    spin.setSingleStep(single_step)
    spin.setValue(value)
    spin.setMinimumWidth(minimum_width)
    if suffix:
        spin.setSuffix(suffix)
    return spin


class AutoAuctionPage(QWidget):
    """自动拍卖页：完整配置表单 + 只读运行状态区 + 开始/停止信号。"""

    # ── Qt 信号（MainWindow 连接）─────────────────────────────────────────
    start_requested: SignalInstance = Signal()
    stop_requested: SignalInstance = Signal()

    # ── 顶部状态区（固定，不随表单锁定/滚动）───────────────────────────────
    catalog: ModelCatalog
    status_panel: QFrame
    start_button: QPushButton
    stop_button: QPushButton
    status_label: QLabel
    phase_label: QLabel
    round_label: QLabel
    saved_label: QLabel
    end_reason_label: QLabel
    last_event_label: QLabel
    error_label: QLabel
    scroll_area: QScrollArea
    form_root: QWidget

    # ── 基础设置 ───────────────────────────────────────────────────────────
    venue_combo: QComboBox
    assistant_combo: QComboBox
    instrument_group_combo: QComboBox
    group_change_hint_label: QLabel

    # ── 模型设置 ───────────────────────────────────────────────────────────
    valuation_model_combo: QComboBox
    valuation_config_combo: QComboBox
    valuation_help_button: HelpIcon
    valuation_description_label: QLabel
    bidding_model_combo: QComboBox
    bidding_help_button: HelpIcon
    bidding_description_label: QLabel

    # ── 公共预算 ───────────────────────────────────────────────────────────
    budget_ratio_spin: QDoubleSpinBox
    budget_offset_spin: QSpinBox
    budget_ratio_help_button: HelpIcon
    budget_offset_help_button: HelpIcon
    special_budget_items: tuple[SpecialBudgetItem, ...]
    special_budget_spins: dict[int, QSpinBox]
    special_budget_help_button: HelpIcon

    # ── 退出与逃跑 ─────────────────────────────────────────────────────────
    exit_strategy_combo: QComboBox
    exit_threshold_container: QWidget
    exit_threshold_spins: tuple[QSpinBox, ...]
    report_check_checkbox: QCheckBox
    report_help_button: HelpIcon
    max_games_spin: QSpinBox

    # ── 道具策略（R1~R5；R6 固定 NONE）─────────────────────────────────────
    round_tabs: QTabWidget
    round_panels: tuple[RoundPolicyPanel, ...]

    # ── 启动确认 ───────────────────────────────────────────────────────────
    pending_clear_checkbox: QCheckBox

    # ── 其它内部状态 ───────────────────────────────────────────────────────
    sections: dict[str, CollapsibleSection]
    _form_layout: QVBoxLayout
    _venue_options: tuple[Venue, ...]
    _assistant_options: tuple[AssistantRole | None, ...]
    _group_options: tuple[InstrumentGroup, ...]
    _exit_options: tuple[ExitStrategy, ...]
    _valuation_models: tuple[ValuationModelInfo, ...]
    _bidding_models: tuple[BiddingModelInfo, ...]
    _config_options: tuple[ValuationConfigOption, ...]
    _loading: bool
    _updating_valuation: bool
    _running: bool
    _stopping: bool
    _snapshot: RunSnapshot | None
    _last_event_message: str
    _last_error: str
    _error_from_feedback: bool
    _error_was_runtime: bool
    _run_had_snapshot: bool

    # ======================================================================
    # 构造
    # ======================================================================
    def __init__(
        self, catalog: ModelCatalog, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        if not isinstance(catalog, ModelCatalog):
            raise TypeError("catalog 必须是 ModelCatalog")
        if not catalog.valuation_models:
            raise ValueError("模型目录没有可用的估价模型，无法构建自动拍卖页。")
        if not catalog.bidding_models:
            raise ValueError("模型目录没有可用的出价模型，无法构建自动拍卖页。")

        self.catalog = catalog
        self._valuation_models = catalog.valuation_models
        self._bidding_models = catalog.bidding_models
        self._venue_options = tuple(Venue)
        self._assistant_options = (None,) + tuple(
            role for role in AssistantRole if role is not AssistantRole.UNKNOWN
        )
        self._group_options = tuple(InstrumentGroup)
        self._exit_options = tuple(strategy for strategy, _ in _EXIT_STRATEGY_LABELS)
        self._config_options = ()
        self.special_budget_items = special_budget_items(catalog.catalog)
        self.special_budget_spins = {}
        self.sections = {}
        self._loading = True
        self._updating_valuation = False
        self._running = False
        self._stopping = False
        self._snapshot = None
        self._last_event_message = ""
        self._last_error = ""
        self._error_from_feedback = False
        self._error_was_runtime = False
        self._run_had_snapshot = False

        self.setObjectName("auto_page")
        app: QApplication | None = QApplication.instance()
        if isinstance(app, QApplication):
            ensure_wheel_guard(app)
        root_layout: QVBoxLayout = QVBoxLayout(self)
        root_layout.setContentsMargins(8, 6, 8, 6)
        root_layout.setSpacing(6)
        root_layout.addWidget(self._build_status_panel())
        root_layout.addWidget(self._build_scroll_area(), 1)
        self._connect_page_signals()
        self._loading = False
        self._refresh_valuation_description()
        self._refresh_bidding_description()
        self._apply_exit_state()
        self._apply_initial_lock_state()
        self._render()

    # ------------------------------------------------------------------ 顶部
    def _build_status_panel(self) -> QFrame:
        panel: QFrame = QFrame(self)
        panel.setObjectName("auto_status_panel")
        panel.setProperty("card", True)
        panel.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )
        self.status_panel = panel
        layout: QVBoxLayout = QVBoxLayout(panel)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(3)

        top_row: QHBoxLayout = QHBoxLayout()
        top_row.setSpacing(8)
        title: QLabel = QLabel("自动拍卖", panel)
        title.setObjectName("auto_status_title_label")
        title.setProperty("role", "sectionTitle")
        top_row.addWidget(title)
        self.status_label = WrappingLabel(IDLE_STATUS, panel)
        self.status_label.setObjectName("auto_status_label")
        self.status_label.setAccessibleName("运行状态")
        top_row.addWidget(self.status_label)
        top_row.addStretch(1)

        self.start_button = QPushButton("开始自动拍卖", panel)
        self.start_button.setObjectName("auto_start_button")
        self.start_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.start_button.setAutoDefault(False)
        self.start_button.setDefault(False)
        self.start_button.setAccessibleName("开始自动拍卖")
        top_row.addWidget(self.start_button)

        self.stop_button = QPushButton("停止", panel)
        self.stop_button.setObjectName("auto_stop_button")
        self.stop_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.stop_button.setAutoDefault(False)
        self.stop_button.setDefault(False)
        self.stop_button.setAccessibleName("停止自动拍卖")
        top_row.addWidget(self.stop_button)
        layout.addLayout(top_row)

        meta_row: QHBoxLayout = QHBoxLayout()
        meta_row.setSpacing(6)
        self.phase_label = QLabel("—", panel)
        self.phase_label.setObjectName("auto_phase_label")
        self.phase_label.setAccessibleName("当前阶段")
        self.round_label = QLabel("—", panel)
        self.round_label.setObjectName("auto_round_label")
        self.round_label.setAccessibleName("当前回合")
        self.saved_label = QLabel("0", panel)
        self.saved_label.setObjectName("auto_saved_label")
        self.saved_label.setAccessibleName("已保存局数")
        self.end_reason_label = QLabel("—", panel)
        self.end_reason_label.setObjectName("auto_end_reason_label")
        self.end_reason_label.setAccessibleName("结束原因")
        for caption, value, cap_name in (
            ("阶段", self.phase_label, "auto_phase_caption"),
            ("回合", self.round_label, "auto_round_caption"),
            ("已保存", self.saved_label, "auto_saved_caption"),
            ("结束原因", self.end_reason_label, "auto_end_reason_caption"),
        ):
            meta_row.addWidget(_make_caption(caption, cap_name, panel))
            meta_row.addWidget(value)
            meta_row.addSpacing(8)
        meta_row.addStretch(1)
        layout.addLayout(meta_row)

        event_row: QHBoxLayout = QHBoxLayout()
        event_row.setSpacing(6)
        self.last_event_label = WrappingLabel(NO_EVENT_TEXT, panel)
        self.last_event_label.setObjectName("auto_last_event_label")
        self.last_event_label.setAccessibleName("最近事件")
        event_row.addWidget(
            _make_caption("最近事件", "auto_last_event_caption", panel)
        )
        event_row.addWidget(self.last_event_label, 1)
        layout.addLayout(event_row)

        self.error_label = WrappingLabel("", panel)
        self.error_label.setObjectName("auto_error_label")
        self.error_label.setAccessibleName("错误")
        self.error_label.setProperty("role", "error")
        self.error_label.setVisible(False)
        layout.addWidget(self.error_label)
        return panel

    def _build_scroll_area(self) -> QScrollArea:
        scroll: QScrollArea = QScrollArea(self)
        scroll.setObjectName("auto_form_scroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        content: QWidget = QWidget()
        content.setObjectName("auto_form_root")
        layout: QVBoxLayout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 6, 2)
        layout.setSpacing(2)
        self.form_root = content
        self._form_layout = layout
        scroll.setWidget(content)
        self.scroll_area = scroll

        self._build_basic_section()
        self._build_models_section()
        self._build_budget_section()
        self._build_exit_section()
        self._build_instruments_section()
        self._build_launch_section()
        layout.addStretch(1)
        return scroll

    def _new_section(
        self, key: str, title: str, *, expanded: bool = True
    ) -> CollapsibleSection:
        section: CollapsibleSection = CollapsibleSection(
            key=key,
            title=title,
            expanded=expanded,
            parent=self.form_root,
        )
        self.sections[key] = section
        self._form_layout.addWidget(section)
        return section

    @staticmethod
    def _inline_holder(section: CollapsibleSection) -> tuple[QWidget, QHBoxLayout]:
        holder: QWidget = QWidget(section.content)
        row: QHBoxLayout = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        return holder, row

    # ------------------------------------------------------------------ 基础
    def _build_basic_section(self) -> None:
        section: CollapsibleSection = self._new_section("basic", "基础")
        holder, row = self._inline_holder(section)

        self.venue_combo = QComboBox(holder)
        self.venue_combo.setObjectName("venue_combo")
        self.venue_combo.setAccessibleName("拍卖会场")
        for venue in self._venue_options:
            self.venue_combo.addItem(venue.value)
        self.venue_combo.setCurrentIndex(0)

        self.assistant_combo = QComboBox(holder)
        self.assistant_combo.setObjectName("assistant_combo")
        self.assistant_combo.setAccessibleName("角色")
        self.assistant_combo.addItem("请选择角色")
        for role in self._assistant_options:
            if role is not None:
                self.assistant_combo.addItem(role.value)
        self.assistant_combo.setCurrentIndex(0)

        self.instrument_group_combo = QComboBox(holder)
        self.instrument_group_combo.setObjectName("instrument_group_combo")
        self.instrument_group_combo.setAccessibleName("仪器组")
        for group in self._group_options:
            self.instrument_group_combo.addItem(group.value)
        self.instrument_group_combo.setCurrentIndex(
            self._group_options.index(DEFAULT_INSTRUMENT_GROUP)
        )

        for caption, combo in (
            ("拍卖会场", self.venue_combo),
            ("角色", self.assistant_combo),
            ("仪器组", self.instrument_group_combo),
        ):
            row.addWidget(QLabel(caption, holder))
            row.addWidget(combo)
            row.addSpacing(14)
        row.addStretch(1)
        section.add_widget(holder)

        self.group_change_hint_label = QLabel("", section.content)
        self.group_change_hint_label.setObjectName("group_change_hint_label")
        self.group_change_hint_label.setStyleSheet("color: #9A5419; font-weight: 600;")
        self.group_change_hint_label.setWordWrap(True)
        self.group_change_hint_label.setVisible(False)
        section.add_widget(self.group_change_hint_label)

    # ------------------------------------------------------------------ 模型
    def _build_models_section(self) -> None:
        section: CollapsibleSection = self._new_section("models", "模型")
        holder: QWidget = QWidget(section.content)
        outer: QVBoxLayout = QVBoxLayout(holder)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(2)
        row: QHBoxLayout = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)

        self.valuation_model_combo = QComboBox(holder)
        self.valuation_model_combo.setObjectName("valuation_model_combo")
        self.valuation_model_combo.setAccessibleName("估价模型")
        for info in self._valuation_models:
            self.valuation_model_combo.addItem(info.display_name)
        self.valuation_model_combo.setCurrentIndex(0)

        self.valuation_config_combo = QComboBox(holder)
        self.valuation_config_combo.setObjectName("valuation_config_combo")
        self.valuation_config_combo.setAccessibleName("估价配置档")
        initial_model: ValuationModelInfo = self._valuation_models[0]
        self._config_options = initial_model.configs
        for option in initial_model.configs:
            self.valuation_config_combo.addItem(option.display_name)
        self.valuation_config_combo.setCurrentIndex(
            self._default_config_index(initial_model)
        )

        self.bidding_model_combo = QComboBox(holder)
        self.bidding_model_combo.setObjectName("bidding_model_combo")
        self.bidding_model_combo.setAccessibleName("出价模型")
        for info in self._bidding_models:
            self.bidding_model_combo.addItem(info.display_name)
        self.bidding_model_combo.setCurrentIndex(0)

        self.valuation_help_button = HelpIcon(
            HELP_VALUATION_MODEL,
            object_name="valuation_help_button",
            accessible_name="估价模型说明",
            parent=holder,
        )
        self.bidding_help_button = HelpIcon(
            HELP_BIDDING_MODEL,
            object_name="bidding_help_button",
            accessible_name="出价模型说明",
            parent=holder,
        )

        row.addWidget(QLabel("估价模型", holder))
        row.addWidget(self.valuation_model_combo)
        row.addWidget(self.valuation_help_button)
        row.addSpacing(10)
        row.addWidget(QLabel("配置档", holder))
        row.addWidget(self.valuation_config_combo)
        row.addSpacing(14)
        row.addWidget(QLabel("出价模型", holder))
        row.addWidget(self.bidding_model_combo)
        row.addWidget(self.bidding_help_button)
        row.addStretch(1)
        outer.addLayout(row)

        desc_row: QHBoxLayout = QHBoxLayout()
        desc_row.setContentsMargins(0, 0, 0, 0)
        desc_row.setSpacing(10)
        self.valuation_description_label = WrappingLabel("", holder)
        self.valuation_description_label.setObjectName("valuation_description_label")
        self.valuation_description_label.setProperty("role", "description")
        self.valuation_description_label.setAccessibleName("估价模型介绍")
        self.bidding_description_label = WrappingLabel("", holder)
        self.bidding_description_label.setObjectName("bidding_description_label")
        self.bidding_description_label.setProperty("role", "description")
        self.bidding_description_label.setAccessibleName("出价模型介绍")
        desc_row.addWidget(self.valuation_description_label, 1)
        desc_row.addWidget(self.bidding_description_label, 1)
        outer.addLayout(desc_row)
        section.add_widget(holder)

    # ------------------------------------------------------------------ 预算
    def _build_budget_section(self) -> None:
        section: CollapsibleSection = self._new_section("budget", "预算")
        holder, row = self._inline_holder(section)

        self.budget_ratio_spin = _make_float_spin(
            holder,
            object_name="budget_ratio_spin",
            minimum=-50.0,
            maximum=50.0,
            value=0.0,
            decimals=2,
            single_step=0.5,
            accessible_name="出价修正系数（%）",
            suffix=" %",
        )
        self.budget_ratio_spin.setFixedWidth(94)
        self.budget_offset_spin = _make_int_spin(
            holder,
            object_name="budget_offset_spin",
            minimum=-500_000,
            maximum=500_000,
            value=0,
            accessible_name="出价修正值",
            single_step=1_000,
            group_separator=True,
        )
        self.budget_offset_spin.setFixedWidth(118)

        self.budget_ratio_help_button = HelpIcon(
            HELP_BUDGET_RATIO,
            object_name="budget_ratio_help_button",
            accessible_name="出价修正系数说明",
            parent=holder,
        )
        self.budget_offset_help_button = HelpIcon(
            HELP_BUDGET_OFFSET,
            object_name="budget_offset_help_button",
            accessible_name="出价修正值说明",
            parent=holder,
        )
        row.addWidget(QLabel("出价修正系数", holder))
        row.addWidget(self.budget_ratio_help_button)
        row.addWidget(self.budget_ratio_spin)
        row.addSpacing(14)
        row.addWidget(QLabel("出价修正值", holder))
        row.addWidget(self.budget_offset_help_button)
        row.addWidget(self.budget_offset_spin)
        row.addStretch(1)
        section.add_widget(holder)

        special_group: QWidget = QWidget(section.content)
        special_group.setObjectName("special_budget_group")
        special_layout: QVBoxLayout = QVBoxLayout(special_group)
        special_layout.setContentsMargins(0, 2, 0, 0)
        special_layout.setSpacing(2)
        special_head: QHBoxLayout = QHBoxLayout()
        special_head.setContentsMargins(0, 0, 0, 0)
        special_head.setSpacing(4)
        special_title: QLabel = QLabel("特别关注藏品预算", special_group)
        special_title.setProperty("role", "fieldTitle")
        special_head.addWidget(special_title)
        self.special_budget_help_button = HelpIcon(
            HELP_SPECIAL_BUDGET,
            object_name="special_budget_help_button",
            accessible_name="特别关注藏品预算说明",
            parent=special_group,
        )
        special_head.addWidget(self.special_budget_help_button)
        special_head.addStretch(1)
        special_layout.addLayout(special_head)
        grid: QGridLayout = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(2)
        for index, item in enumerate(self.special_budget_items):
            cell: QWidget = QWidget(special_group)
            cell_row: QHBoxLayout = QHBoxLayout(cell)
            cell_row.setContentsMargins(0, 0, 0, 0)
            cell_row.setSpacing(4)
            spin: QSpinBox = _make_int_spin(
                cell,
                object_name=f"special_budget_{item.item_id}_spin",
                minimum=0,
                maximum=item.maximum,
                value=0,
                accessible_name=f"{item.name}预算（0~{item.maximum:,}）",
                single_step=10_000,
                group_separator=True,
            )
            spin.setFixedWidth(112)
            self.special_budget_spins[item.item_id] = spin
            cell_row.addWidget(QLabel(item.name, cell))
            cell_row.addWidget(spin)
            cell_row.addStretch(1)
            grid.addWidget(cell, index // 3, index % 3)
        special_layout.addLayout(grid)
        section.add_widget(special_group)

    # ------------------------------------------------------------------ 退出
    def _build_exit_section(self) -> None:
        section: CollapsibleSection = self._new_section("exit", "退出")
        holder, row = self._inline_holder(section)

        self.exit_strategy_combo = QComboBox(holder)
        self.exit_strategy_combo.setObjectName("exit_strategy_combo")
        self.exit_strategy_combo.setAccessibleName("退出策略")
        for strategy in self._exit_options:
            label: str = ""
            for option, text in _EXIT_STRATEGY_LABELS:
                if option is strategy:
                    label = text
            self.exit_strategy_combo.addItem(label)
        self.exit_strategy_combo.setCurrentIndex(0)
        self.report_check_checkbox = QCheckBox("启用路人逃跑判定", holder)
        self.report_check_checkbox.setObjectName("report_check_checkbox")
        self.report_check_checkbox.setChecked(False)
        self.report_check_checkbox.setAccessibleName("启用路人逃跑判定")
        self.report_check_checkbox.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.report_help_button = HelpIcon(
            HELP_REPORT_CHECK,
            object_name="report_help_button",
            accessible_name="举报逃跑判定说明",
            parent=holder,
        )

        row.addWidget(QLabel("退出策略", holder))
        row.addWidget(self.exit_strategy_combo)
        row.addSpacing(16)
        row.addWidget(self.report_check_checkbox)
        row.addWidget(self.report_help_button)
        row.addStretch(1)
        section.add_widget(holder)

        self.exit_threshold_container = QWidget(section.content)
        self.exit_threshold_container.setObjectName("exit_threshold_container")
        threshold_row: QHBoxLayout = QHBoxLayout(self.exit_threshold_container)
        threshold_row.setContentsMargins(0, 0, 0, 0)
        threshold_row.setSpacing(4)
        threshold_row.addWidget(
            QLabel("退出阈值（低于即退出；0 = 不设限）", self.exit_threshold_container)
        )
        threshold_row.addSpacing(4)
        spins: list[QSpinBox] = []
        for index in range(6):
            round_no: int = index + 1
            threshold_row.addWidget(
                _make_caption(
                    f"R{round_no}",
                    f"exit_threshold_caption_r{round_no}",
                    self.exit_threshold_container,
                )
            )
            spin_threshold: QSpinBox = _make_int_spin(
                self.exit_threshold_container,
                object_name=f"exit_threshold_r{round_no}",
                minimum=0,
                maximum=50_000_000,
                value=0,
                accessible_name=f"R{round_no} 退出阈值",
                single_step=10_000,
                group_separator=True,
            )
            spin_threshold.setFixedWidth(104)
            spins.append(spin_threshold)
            threshold_row.addWidget(spin_threshold)
            threshold_row.addSpacing(2)
        self.exit_threshold_spins = tuple(spins)
        threshold_row.addStretch(1)
        section.add_widget(self.exit_threshold_container)

    # ------------------------------------------------------------------ 道具
    def _build_instruments_section(self) -> None:
        section: CollapsibleSection = self._new_section("instruments", "道具")
        initial_group: InstrumentGroup = DEFAULT_INSTRUMENT_GROUP
        self.round_tabs = QTabWidget(section.content)
        self.round_tabs.setObjectName("round_tabs")
        self.round_tabs.setAccessibleName("R1~R5 道具策略")
        self.round_tabs.setUsesScrollButtons(False)
        panels: list[RoundPolicyPanel] = []
        for round_no in range(1, 6):
            panel: RoundPolicyPanel = RoundPolicyPanel(
                round_no, initial_group, self.round_tabs
            )
            panels.append(panel)
            self.round_tabs.addTab(panel, f"R{round_no}")
        self.round_panels = tuple(panels)
        r6_note: QLabel = QLabel("R6 不使用道具", self.round_tabs)
        r6_note.setProperty("role", "hint")
        self.round_tabs.setCornerWidget(r6_note, Qt.Corner.TopRightCorner)
        section.add_widget(self.round_tabs)

    # ------------------------------------------------------------------ 启动
    def _build_launch_section(self) -> None:
        section: CollapsibleSection = self._new_section("launch", "启动")
        holder, row = self._inline_holder(section)

        self.max_games_spin = _make_int_spin(
            holder,
            object_name="max_games_spin",
            minimum=0,
            maximum=999,
            value=1,
            accessible_name="最多连续局数（0 = 不设限）",
            single_step=1,
        )
        self.max_games_spin.setSuffix(" 局")
        self.max_games_spin.setFixedWidth(88)
        self.max_games_spin.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self.pending_clear_checkbox = QCheckBox(
            "确认游戏安全，清除上次未完成动作（仅本次）", holder
        )
        self.pending_clear_checkbox.setObjectName("auto_pending_clear_checkbox")
        self.pending_clear_checkbox.setChecked(False)
        self.pending_clear_checkbox.setAccessibleName(
            "确认游戏安全，清除上次未完成动作（仅本次）"
        )
        self.pending_clear_checkbox.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        row.addWidget(QLabel("最多连续局数（0 = 不设限）", holder))
        row.addWidget(self.max_games_spin)
        row.addSpacing(16)
        row.addWidget(self.pending_clear_checkbox)
        row.addStretch(1)
        section.add_widget(holder)

    # ======================================================================
    # 信号接线与联动
    # ======================================================================
    def _connect_page_signals(self) -> None:
        self.start_button.clicked.connect(self._on_start_clicked)
        self.stop_button.clicked.connect(self._on_stop_clicked)
        self.instrument_group_combo.currentIndexChanged.connect(
            self._on_instrument_group_changed
        )
        self.valuation_model_combo.currentIndexChanged.connect(
            self._on_valuation_model_changed
        )
        self.bidding_model_combo.currentIndexChanged.connect(
            self._on_bidding_model_changed
        )
        self.exit_strategy_combo.currentIndexChanged.connect(
            self._on_exit_strategy_changed
        )

    def _on_start_clicked(self, checked: bool = False) -> None:
        _ = checked
        self.start_requested.emit()

    def _on_stop_clicked(self, checked: bool = False) -> None:
        _ = checked
        self.stop_requested.emit()

    def _on_instrument_group_changed(self, index: int) -> None:
        if self._loading or not 0 <= index < len(self._group_options):
            return
        group: InstrumentGroup = self._group_options[index]
        removed: list[InstrumentId] = []
        for panel in self.round_panels:
            removed.extend(panel.set_instrument_group(group))
        names: list[str] = []
        for instrument in removed:
            if instrument.value not in names:
                names.append(instrument.value)
        if names:
            self.group_change_hint_label.setText(
                _GROUP_HINT_REMOVED.format(names="、".join(names))
            )
        else:
            self.group_change_hint_label.clear()
        self.group_change_hint_label.setVisible(bool(names))

    def _on_valuation_model_changed(self, index: int) -> None:
        if self._loading or self._updating_valuation:
            return
        if not 0 <= index < len(self._valuation_models):
            return
        info: ValuationModelInfo = self._valuation_models[index]
        self._config_options = info.configs
        self._updating_valuation = True
        try:
            self.valuation_config_combo.clear()
            for option in info.configs:
                self.valuation_config_combo.addItem(option.display_name)
            self.valuation_config_combo.setCurrentIndex(
                self._default_config_index(info)
            )
        finally:
            self._updating_valuation = False
        self._refresh_valuation_description()

    def _on_bidding_model_changed(self, index: int) -> None:
        _ = index
        if self._loading:
            return
        self._refresh_bidding_description()

    def _refresh_valuation_description(self) -> None:
        info: ValuationModelInfo | None = self._current_valuation_model()
        self.valuation_description_label.setText(
            "" if info is None else info.description
        )

    def _refresh_bidding_description(self) -> None:
        info: BiddingModelInfo | None = self._current_bidding_model()
        self.bidding_description_label.setText(
            "" if info is None else info.description
        )

    def _on_exit_strategy_changed(self, index: int) -> None:
        _ = index
        if self._loading:
            return
        self._apply_exit_state()

    # ------------------------------------------------------------------ 取值
    def _current_venue(self) -> Venue | None:
        index: int = self.venue_combo.currentIndex()
        if 0 <= index < len(self._venue_options):
            return self._venue_options[index]
        return None

    def _current_assistant(self) -> AssistantRole | None:
        index: int = self.assistant_combo.currentIndex()
        if 0 <= index < len(self._assistant_options):
            return self._assistant_options[index]
        return None

    def _current_group(self) -> InstrumentGroup | None:
        index: int = self.instrument_group_combo.currentIndex()
        if 0 <= index < len(self._group_options):
            return self._group_options[index]
        return None

    def _current_valuation_model(self) -> ValuationModelInfo | None:
        index: int = self.valuation_model_combo.currentIndex()
        if 0 <= index < len(self._valuation_models):
            return self._valuation_models[index]
        return None

    def _current_valuation_config(self) -> ValuationConfigOption | None:
        index: int = self.valuation_config_combo.currentIndex()
        if 0 <= index < len(self._config_options):
            return self._config_options[index]
        return None

    def _current_bidding_model(self) -> BiddingModelInfo | None:
        index: int = self.bidding_model_combo.currentIndex()
        if 0 <= index < len(self._bidding_models):
            return self._bidding_models[index]
        return None

    def _current_exit_strategy(self) -> ExitStrategy | None:
        index: int = self.exit_strategy_combo.currentIndex()
        if 0 <= index < len(self._exit_options):
            return self._exit_options[index]
        return None

    @staticmethod
    def _default_config_index(info: ValuationModelInfo) -> int:
        default_name: str = info.default_config_name
        for index, option in enumerate(info.configs):
            if option.name == default_name:
                return index
        return 0

    def _apply_exit_state(self) -> None:
        strategy: ExitStrategy | None = self._current_exit_strategy()
        is_threshold: bool = strategy is ExitStrategy.THRESHOLD_PER_ROUND
        self.exit_threshold_container.setVisible(is_threshold)
        self.exit_threshold_container.setEnabled(is_threshold)

    def _refresh_dynamic_state(self) -> None:
        """重新计算联动置灰/可见性（锁定解除后调用；幂等，不改有效用户配置）。"""
        self._apply_exit_state()
        for panel in self.round_panels:
            panel.refresh_state()

    def _apply_initial_lock_state(self) -> None:
        self.form_root.setEnabled(True)
        self.start_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.stop_button.setText("停止")

    # ======================================================================
    # 公开 API：草稿、确认与错误
    # ======================================================================
    def pending_clear_confirmed(self) -> bool:
        """是否已勾选“确认游戏安全，清除上次未完成动作（仅本次）”。"""
        return bool(self.pending_clear_checkbox.isChecked())

    def clear_launch_flags(self) -> None:
        """开始成功后清空一次性启动确认；不改变其他配置、错误或表单。"""
        self.pending_clear_checkbox.setChecked(False)

    def set_form_error(self, message: str | None) -> None:
        """显示/清除表单或启动前错误（仅更新错误区，不改变运行状态）。

        ``None`` 或空白消息 = 清除错误并重置运行错误标记；非空消息 = 显示为最后错误。
        MainWindow 在开始前调用 ``set_form_error(None)`` 清掉上一轮错误。
        """
        text: str = "" if message is None else message.strip()
        self._last_error = text
        if not text:
            self._error_from_feedback = False
            self._error_was_runtime = False
        self._render()

    def collect_draft(self) -> RunConfigDraft:
        """从当前控件读取并映射为 ``RunConfigDraft``（不调用 builder、不写控件）。

        - 不读磁盘、不创建线程、不改控件、不静默修正任何数值；
        - 未选角色（占位）或策略内部不一致时抛 ``AutoFormError(ValueError)``，
          消息为中文整体说明，MainWindow 可直接展示 ``str(exc)``；
        - 出价模型私有参数不在界面配置，固定取所选出价模型的目录默认设置；
        - ``special_item_budgets`` 恒按目录顺序传六项（0 也传；builder 只保留非零）；
        - ``round_instrument_policies`` 恒为 6 项，R6 恒 ``no_instrument()``；
        - 非阈值退出策略固定 ``round_exit_thresholds=(0,0,0,0,0,0)``。
        """
        assistant: AssistantRole | None = self._current_assistant()
        if assistant is None:
            raise AutoFormError("请先选择角色。")
        venue: Venue | None = self._current_venue()
        if venue is None:
            raise AutoFormError("请选择拍卖会场。")
        group: InstrumentGroup | None = self._current_group()
        if group is None:
            raise AutoFormError("请选择仪器组。")
        valuation_model: ValuationModelInfo | None = self._current_valuation_model()
        if valuation_model is None:
            raise AutoFormError("请选择估价模型。")
        valuation_option: ValuationConfigOption | None = (
            self._current_valuation_config()
        )
        if valuation_option is None:
            raise AutoFormError("请选择估价配置档。")
        bidding_model: BiddingModelInfo | None = self._current_bidding_model()
        if bidding_model is None:
            raise AutoFormError("请选择出价模型。")
        exit_strategy: ExitStrategy | None = self._current_exit_strategy()
        if exit_strategy is None:
            raise AutoFormError("请选择退出策略。")

        policies: list[InstrumentPolicy] = []
        for panel in self.round_panels:
            policies.append(panel.collect_policy())
        # R6（价高者得）恒不使用道具；页面没有 R6 道具页。
        policies.append(no_instrument())

        if exit_strategy is ExitStrategy.THRESHOLD_PER_ROUND:
            thresholds: tuple[int, ...] = tuple(
                spin.value() for spin in self.exit_threshold_spins
            )
        else:
            thresholds = (0, 0, 0, 0, 0, 0)

        special_budgets: tuple[SpecialItemBudget, ...] = tuple(
            SpecialItemBudget(
                item_id=item.item_id,
                amount=self.special_budget_spins[item.item_id].value(),
            )
            for item in self.special_budget_items
        )

        # 模型私有参数不在界面出现，统一取所选出价模型的目录默认设置。
        settings: BiddingSettingsDraft = BiddingSettingsDraft.from_settings(
            bidding_model.default_settings
        )

        return RunConfigDraft(
            venue=venue,
            assistant=assistant,
            instrument_group=group,
            valuation_model_id=valuation_model.model_id,
            valuation_config=valuation_option.name,
            bidding_model_id=bidding_model.model_id,
            budget_ratio_percent=float(self.budget_ratio_spin.value()),
            budget_offset=self.budget_offset_spin.value(),
            special_item_budgets=special_budgets,
            round_instrument_policies=tuple(policies),
            exit_strategy=exit_strategy,
            round_exit_thresholds=thresholds,
            report_check_enabled=bool(self.report_check_checkbox.isChecked()),
            bidding_settings=settings,
            max_games=self.max_games_spin.value(),
            required_min_assets=0,
        )

    # ======================================================================
    # 公开 API：运行状态转发
    # ======================================================================
    def set_running_state(self, running: bool, stopping: bool = False) -> None:
        """运行中锁定全部表单；恢复时重新计算联动置灰状态（可重复调用）。

        - ``running=True``：禁用滚动内容根容器（所有表单控件 ``isEnabled()``
          为 False，含 R1~R5 标签、模型、预算、启动确认勾选）；
          开始按钮禁用；状态区、滚动区、停止按钮仍可用；
        - ``stopping=True``（仅 running 时有效）：停止按钮禁用并显示“正在停止…”，
          状态区同步显示“正在停止…”；终态快照仍照常显示最终状态；
        - ``running=False``：恢复表单与开始按钮，停止按钮禁用并显示“停止”；
          若未收到终态快照就解锁，不保留“运行中”假象（丢弃 RUNNING 快照）。
        """
        running_on: bool = bool(running)
        stopping_on: bool = bool(stopping) and running_on
        was_running: bool = self._running
        self._running = running_on
        self._stopping = stopping_on

        if running_on and not was_running:
            # 新一次运行开始：清掉上一轮终态的展示与错误。若调用方先转发了本轮
            # RUNNING 快照，则保留它（避免清掉刚开始的本轮信息）。
            if self._snapshot is None or self._snapshot.status is not RunStatus.RUNNING:
                self._snapshot = None
                self._last_event_message = ""
                self._last_error = ""
                self._error_from_feedback = False
                self._error_was_runtime = False
                self._run_had_snapshot = False
            else:
                self._run_had_snapshot = True

        if not running_on:
            if (
                self._snapshot is not None
                and self._snapshot.status is RunStatus.RUNNING
            ):
                # 解锁却没有终态快照：丢弃陈旧的 RUNNING，避免恢复后仍显示“运行中”。
                self._snapshot = None

        self.form_root.setEnabled(not running_on)
        self.start_button.setEnabled(not running_on)
        self.stop_button.setEnabled(running_on and not stopping_on)
        self.stop_button.setText(
            STOPPING_STATUS if (running_on and stopping_on) else "停止"
        )
        if not running_on:
            self._refresh_dynamic_state()
        self._render()

    def set_run_feedback(
        self,
        snapshot: RunSnapshot | None = None,
        events: tuple[RunEvent, ...] = (),
        error: str | None = None,
    ) -> None:
        """更新状态区（由 MainWindow 在启动/轮询/终态调用）。

        - ``snapshot``：只读运行快照；终态状态映射中文并显示结束原因；
        - ``events``：仅本次新事件；取最后一条 message 非空的消息作为
          “最近事件 / 决策摘要”（不清空历史，不依赖事件全量）。本批若有
          ``EventKind.ERROR`` 且未显式传 error，可作为最后错误；
        - ``error``：非空显示错误并体现失败；``""`` 明确清除错误（及失败标记）；
          ``None`` 保留先前错误（不覆盖、不清空）；
        - ``snapshot=None`` 且 ``error`` 为 None/""：运行中显示“运行中”，
          空闲时保持“待机”；若已有终态快照则继续显示该终态；
        - ``snapshot=None`` 且 error 非空：清掉旧快照展示；本轮已展示过快照（运行中
          发生的失败）显示“失败”，本轮尚未拿到任何快照（启动阶段/启动前失败，
          如 worker 未接线或会话创建失败）显示“启动失败”。
        """
        error_text: str = "" if error is None else error.strip()
        if snapshot is not None:
            self._snapshot = snapshot
            self._run_had_snapshot = True
            if error is not None:
                if error_text:
                    self._last_error = error_text
                    self._error_from_feedback = True
                    self._error_was_runtime = bool(
                        self._running
                        or self._stopping
                        or snapshot.status is RunStatus.RUNNING
                    )
                else:
                    self._last_error = ""
                    self._error_from_feedback = False
                    self._error_was_runtime = False
            # error is None：保留先前错误与错误来源标记（不因默认参数清空）。
        else:
            if error is not None:
                if error_text:
                    self._snapshot = None
                    self._last_error = error_text
                    self._error_from_feedback = True
                    self._error_was_runtime = bool(
                        (self._running or self._stopping)
                        and self._run_had_snapshot
                    )
                else:
                    self._last_error = ""
                    self._error_from_feedback = False
                    self._error_was_runtime = False
            # error is None 且 snapshot is None：不改变快照/错误，仅按当前状态重绘。

        if error is None:
            event_error: str | None = _last_error_event_message(events)
            if event_error is not None:
                self._last_error = event_error

        event_message: str | None = _last_meaningful_event_message(events)
        if event_message is not None:
            self._last_event_message = event_message
        elif not self._last_event_message and snapshot is not None:
            snapshot_message: str = snapshot.message.strip()
            if snapshot_message:
                self._last_event_message = snapshot_message

        self._render()

    # ======================================================================
    # 状态区渲染
    # ======================================================================
    def _render(self) -> None:
        snapshot: RunSnapshot | None = self._snapshot
        status_text: str
        phase_text: str
        round_text: str
        saved_text: str
        end_reason_text: str
        if snapshot is not None:
            if snapshot.status is RunStatus.RUNNING:
                if self._error_from_feedback and self._last_error:
                    status_text = "失败"
                elif self._stopping:
                    status_text = STOPPING_STATUS
                else:
                    status_text = run_status_text(snapshot.status)
            else:
                status_text = run_status_text(snapshot.status)
            phase_text = describe_phase(snapshot.session_state, snapshot.round_state)
            round_text = "—" if snapshot.round_no == 0 else f"R{snapshot.round_no}"
            saved_text = str(snapshot.saved_games)
            end_reason_text = (
                "—"
                if snapshot.end_reason is RunEndReason.NONE
                else run_end_reason_text(snapshot.end_reason)
            )
        else:
            if self._error_from_feedback and self._last_error:
                status_text = "失败" if self._error_was_runtime else "启动失败"
            elif self._stopping:
                status_text = STOPPING_STATUS
            elif self._running:
                status_text = "运行中"
            else:
                status_text = IDLE_STATUS
            phase_text = "—"
            round_text = "—"
            saved_text = "0"
            end_reason_text = "—"

        self.status_label.setText(status_text)
        self.phase_label.setText(phase_text)
        self.round_label.setText(round_text)
        self.saved_label.setText(saved_text)
        self.end_reason_label.setText(end_reason_text)
        self.last_event_label.setText(self._last_event_message or NO_EVENT_TEXT)
        self.error_label.setText(self._last_error)
        self.error_label.setVisible(bool(self._last_error))
