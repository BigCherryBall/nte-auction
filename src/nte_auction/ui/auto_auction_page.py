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
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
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
from nte_auction.models.valuation.config import PointEstimator, ValuationConfig
from nte_auction.ui.auto_widgets import (
    AutoFormError,
    CollapsibleSection,
    RoundPolicyPanel,
    WrappingLabel,
    make_hint_label,
)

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
    SessionState.PREFLIGHT: "启动前预检",
    SessionState.ENSURE_AUCTION_HOME: "返回拍卖主界面",
    SessionState.PREPARE_SETUP: "准备开局",
    SessionState.START_GAME: "开始对局",
    SessionState.IN_GAME: "对局中",
    SessionState.SETTLEMENT: "结算中",
    SessionState.PERSIST_GAME: "保存对局",
    SessionState.RETURN_HOME: "返回拍卖主界面",
    SessionState.STOPPED: "已停止",
    SessionState.BLOCKED: "已阻断",
    SessionState.FAILED: "失败",
    SessionState.COMPLETED: "已完成",
}

ROUND_STATE_TEXT: dict[RoundState, str] = {
    RoundState.ROUND_SYNC: "同步回合画面",
    RoundState.INSTRUMENT_DECIDE: "道具决策",
    RoundState.INSTRUMENT_APPLY: "使用道具",
    RoundState.COLLECT_FINAL: "采集最终快照",
    RoundState.VALUATION: "估价",
    RoundState.REPORT_CHECK: "举报核查",
    RoundState.BIDDING: "出价决策",
    RoundState.EXIT_GATE: "退出判定",
    RoundState.EXIT_APPLY: "执行退出",
    RoundState.BID_PLAN: "制定出价计划",
    RoundState.ENTER_AMOUNT: "输入出价金额",
    RoundState.VERIFY_AMOUNT: "核对出价金额",
    RoundState.SUBMIT_BID: "提交出价",
    RoundState.WAIT_RESULT: "等待出价结果",
}

RUN_END_REASON_TEXT: dict[RunEndReason, str] = {
    RunEndReason.NONE: "—",
    RunEndReason.MAX_GAMES_REACHED: "达到最多连续局数",
    RunEndReason.USER_STOPPED: "用户请求停止",
    RunEndReason.USER_STOPPED_ACTIVE_ROUND: "用户请求停止（当前回合进行中）",
    RunEndReason.PENDING_ACTIONS_BLOCKED: "存在历史未决动作，启动被安全门阻断",
    RunEndReason.ACTIVE_ROUND_BLOCKED: "检测到活跃回合，启动被安全门阻断",
    RunEndReason.PREFLIGHT_FAILED: "启动前预检失败",
    RunEndReason.NAVIGATION_FAILED: "页面导航失败",
    RunEndReason.OBSERVATION_TIMEOUT: "观察/识图超时",
    RunEndReason.UNEXPECTED_PAGE: "出现预期之外的页面",
    RunEndReason.ROUND_SEQUENCE_VIOLATION: "回合顺序异常",
    RunEndReason.ROLE_MISMATCH: "角色与配置不一致",
    RunEndReason.SETUP_FAILED: "开局准备失败",
    RunEndReason.START_GAME_FAILED: "开始对局失败",
    RunEndReason.VALUATION_FAILED: "估价失败",
    RunEndReason.VALUATION_NOT_RELIABLE: "估价结果不可靠",
    RunEndReason.BIDDING_FAILED: "出价决策失败",
    RunEndReason.BID_GATE_REJECTED: "出价被安全门拒绝",
    RunEndReason.AMOUNT_VERIFY_FAILED: "出价金额核对失败",
    RunEndReason.BID_NOT_SENT: "出价未送出",
    RunEndReason.BID_NOT_CONFIRMED: "出价未确认",
    RunEndReason.SAVE_FAILED: "对局保存失败",
    RunEndReason.EXIT_NOT_CONFIRMED: "退出未确认",
    RunEndReason.REPORT_CHECK_FAILED: "举报核查失败",
    RunEndReason.LEDGER_FAILED: "动作账本失败",
    RunEndReason.SELF_ALREADY_EXITED: "本人已退出对局",
    RunEndReason.INTERNAL_ERROR: "内部错误",
}

IDLE_STATUS: str = "待机"
STOPPING_STATUS: str = "正在停止…"
NO_EVENT_TEXT: str = "尚无事件"

# 下拉项显示（枚举值 + 中文；顺序来自枚举定义顺序）。
_EXIT_STRATEGY_LABELS: tuple[tuple[ExitStrategy, str], ...] = (
    (ExitStrategy.NEVER, "始终不退出（NEVER）"),
    (ExitStrategy.MODEL_SUGGESTION, "信任模型建议（MODEL_SUGGESTION）"),
    (ExitStrategy.THRESHOLD_PER_ROUND, "每回合系统估价阈值（THRESHOLD_PER_ROUND）"),
)

_SPECIAL_BUDGET_ORDER_NOTE: str = (
    "顺序为碧波天垂（#4，上限 30,000,000）、「永恒之心」（#7，3,000,000）、"
    "金锦鲤雕像（#1）、Pendragon模型（#2）、夜光杯（#3）、翠刃（#5）"
    "（后四项上限各 10,000,000）。"
)


# ─────────────────────────────────────────────────────────────────────────────
# 展示文本（中文口径；测试会断言这些关键语义）
# ─────────────────────────────────────────────────────────────────────────────

_BASIC_HELP_TEXT: str = (
    "场地与仪器组由程序在开局前核对，必要时按游戏内实际情况切换；角色只核对，"
    "不会自动切换——请选择与当前游戏内帮手一致的角色（程序不会替你猜）。"
    "未选择角色时不能开始。修改仪器组会移除各回合主选/候补中不属于新组的道具"
    "（含隐藏的候补状态），并显示提示，请随后核对各回合道具策略。"
)

_GROUP_HINT_REMOVED: str = (
    "仪器组已变更，已移除不属于新组的道具，请核对各回合道具策略与使用方式。"
    "已移除：{names}。"
)
_GROUP_HINT_NONE: str = (
    "仪器组已变更，未移除失效道具，请核对各回合道具策略与使用方式。"
)

_BUDGET_FORMULA_TEXT: str = (
    "预算口径（与 simple_linear 当前实现一致）：\n"
    "· 预估价 = 估价模型输出的本局藏品总价值分布均值 mean（不是某个分位点，"
    "也不是可配置的 price_estimate）。\n"
    "· 出价修正系数（%）：budget_ratio = 百分数 ÷ 100，例如 12.5 → 0.125；"
    "允许 -50.0 ~ 50.0。\n"
    "· 预算上限 = max(1, floor(mean + mean × budget_ratio + 出价修正值 + "
    "Σ 特别关注藏品预算))。\n"
    "· 特别关注藏品预算只对已确认出现的清单内藏品逐件累加；同一种出现多次按"
    "每件分别累加；默认 0 = 不额外修正。\n"
    "· 这个“预算上限”只是模型预算上限，不等于当前资产/可用金额；最终出价还要"
    "通过资产上限与出价安全门检查：模型原值超过可用资产时，由框架显式截断为"
    "可用资产额（clamped_by_assets），记录警告（WARNING）后继续提交，不会交给"
    "游戏自动截断；仅当资产为 0 或无法确认时才拒绝出价并停止。"
)

_BUDGET_RATIO_HELP_TEXT: str = (
    "budget_ratio = 出价修正系数（%）÷ 100，例如 12.5 → 0.125；"
    "可填 -50.0 ~ 50.0（含端点，2 位小数）。"
)

_BUDGET_OFFSET_HELP_TEXT: str = (
    "出价修正值：整数 -500,000 ~ 500,000（含端点），默认 0；"
    "正值抬高预算上限，负值压低预算上限。"
)

_SPECIAL_BUDGET_HELP_TEXT: str = (
    "特别关注藏品预算是自定义关注清单，不是“大红件”（价值 ≥ 500 万）清单："
    "游戏口径的大红件为图鉴 item_id 1~6（含超级存储盘 #6），本清单用「永恒之心」"
    "（#7）替代了它。本清单不是按价值阈值筛出来的，请按图鉴正式名称与 item_id 核对。"
    "预算按已确认出现的清单内藏品逐件累加（同一种出现多次，每件分别累加）；"
    "0 = 不因这类藏品额外修正，默认全部为 0。"
    + _SPECIAL_BUDGET_ORDER_NOTE
)

_EXIT_HELP_TEXT: str = (
    "退出策略说明：\n"
    "· 始终不退出（NEVER）：忽略模型的退出建议，本次运行不主动退出。\n"
    "· 信任模型建议（MODEL_SUGGESTION）：仅在本策略下采用当前出价模型的 "
    "suggest_exit；模型建议为真时，本回合不提交出价并退出。该建议只在正常局且"
    "已有其他玩家历史出价时可能为真——天黑了、R1 或没有对手历史时模型不会"
    "建议退出（这是当前模型口径，不是系统独立判断）。\n"
    "· 每回合系统估价阈值（THRESHOLD_PER_ROUND）：当前系统估价严格小于该回合"
    "阈值才退出（是“小于”，不是“小于等于”）；阈值 0 = 不设限（不会触发）；"
    "system_estimate = 0 表示未知，不触发退出。\n"
    "· 退出决定在本回合出价提交前生效；退出动作的确认、记录与后续流程由中枢处理。"
)

_EXIT_THRESHOLD_HELP_TEXT: str = (
    "R1~R6 每回合阈值：整数 0 ~ 50,000,000。仅当退出策略为“每回合系统估价阈值”"
    "时显示并生效；严格小于阈值才退出；阈值 0 = 不设限；system_estimate = 0"
    "（未知）不触发。非阈值策略下即使这里留有隐藏数值，收集时也固定为全 0。"
)

_REPORT_HELP_TEXT: str = (
    "逃跑判定（举报核查，默认关闭）：启用后，程序通过举报界面读取其他玩家等级——"
    "等级 0 判为已退出；与历史“曾出价 0”按 OR 合并判断，并记住已判退出。"
    "打开举报页有耗时，且受每回合时间预算约束：时间不足时会跳过本次核查，"
    "不是每回合必做。默认关闭；不勾选时不会打开举报页。"
)

_INSTRUMENTS_HELP_TEXT: str = (
    "道具策略只配置 R1~R5；R6（价高者得）固定不使用道具（no_instrument），"
    "因此没有 R6 道具页（R6 退出阈值仍在上方设置）。每回合最多使用一件道具："
    "按所选分支的顺序取本局尚未使用的第一个；“直接按顺序使用”始终取主选第一个"
    "未用项，不显示条件区；“条件使用”在每回合使用任何道具之前只评估一次。"
)

_CONDITION_HELP_TEXT: str = (
    "条件填写帮助（所有条件都看上一已完成回合的最终快照）：\n"
    "· 所有启用条件统一读取上一已完成回合的最终快照；R1 没有上一回合，条件策略"
    "直接不满足（走候补分支），不能用当前估算去猜。\n"
    "· 阈值 0 = 不设限（该行成立）；正阈值做严格“大于”比较，读数未知或矛盾时"
    "该行不成立。\n"
    "· 系统估价大于：比较上一已完成回合最终快照中的系统“当前估价”读数，读数"
    "未知且阈值大于 0 时不成立。\n"
    "· 总格数大于：优先用公开精确的 TotalCells 情报；没有精确情报时，由公共末件"
    "估算接口 estimate_total_cells 对上一已完成回合最终快照的公共末件计算；"
    "多条精确 TotalCells 互相矛盾时不采用估算值，正阈值行保守不成立。评估结果"
    "记录 total_cells 与 total_cells_precise（是否精确）。\n"
    "· 存在轮廓（完整 25 种，按行×列）与存在品质（6 种，不含未知）：同行为“存在"
    "所选任意一种”；“不限制”与具体项互斥：勾选“不限制”会清空并禁用具体项；"
    "若要选具体项，请先取消“不限制”再勾选；全部不选也等于不限制。\n"
    "· 箱子类型（16 种）/ 场地 buff（7 种）：选“不限制”= None；读不到箱子、"
    "场地未知或矛盾时该条件不成立。\n"
    "· R2 起，启用但所有字段都未设置的行恒真（例如阈值 0、“不限制”）；在“任一"
    "满足（ANY）”下，这样的一行会让整个条件成立。R1 没有上一回合，条件策略一律"
    "不满足，不会因空条件或空行而成立。UI 默认 3 行全部未启用，请只启用真正"
    "需要的行。\n"
    "· R2 起，没有任何启用条件时，条件整体视为成立（走主选）；R1 没有上一回合，"
    "条件策略一律不满足（走候补/不用，即使没有任何启用条件）。条件不满足时走"
    "候补（候补为空 = 不使用道具）。\n"
    "· 每回合最多 3 条条件，只收集启用的行；逐条条件评估结果、所用快照、"
    "最终分支与选中的道具由中枢记录到决策记录中。"
)

_ADVANCED_HELP_TEXT: str = (
    "以下均为出价模型的私有参数（未知/直觉类调参项，不是公共预算）：公共预算"
    "（出价修正系数、出价修正值、特别关注藏品预算）只在“公共预算”区域配置，"
    "不在此处重复出现。\n"
    "约束：三档概率各在 (0, 1] 内且三档之和必须为 1；R1 对手 H 三档比例必须"
    "按低到高非递减；各比例/权重非负。“天黑了” R1~R6 的 6 个固定比例即使某回合"
    "不使用道具也会保留并参与对应回合计算。参数没有把握时建议保留目录默认值；"
    "点击开始后由 build_run_config 统一校验，不合法会把字段原因显示在错误区。"
)

_ADVANCED_EXIT_HELP_TEXT: str = (
    "退出建议阈值（仅影响模型给出的 suggest_exit 判断；是否真的退出仍取决于上方"
    "退出策略）：小格阈值、低均价阈值、街头溢价均为非负整数；未知比例为 0~1。"
)

_ADVANCED_DARK_HELP_TEXT: str = (
    "“天黑了”场景 R1~R6 的固定出价比例（整数百分比 1~100）；R6 即使不使用道具"
    "也保留该比例。默认 6 项来自模型目录的 default_settings。"
)

_ADVANCED_RATIO_HELP_TEXT: str = (
    "R1 对手最高价 H 的三档开局先验比例（低 / 中 / 高；锚定修正后仓库价的比例）："
    "非负小数，且必须按低到高非递减。"
)

_ADVANCED_PROBABILITY_HELP_TEXT: str = (
    "R1 对手 H 三档概率与 R2+ 对手 H 三档概率：每档在 (0, 1] 内，三档之和必须为 1"
    "（由 build_run_config 校验并给出字段错误）。"
)

_ADVANCED_RAISE_HELP_TEXT: str = (
    "仅一次历史出价时的加价比例、高场景额外加价比例、趋势外推权重：均为非负小数。"
)

_LAUNCH_HELP_TEXT: str = (
    "仅在游戏当前不在回合/结算/举报/退出确认等活跃页面，且你已核对未决动作"
    "（曾发出但尚未确认的动作）时勾选。这是 P2 启动安全门的一次性显式确认："
    "正常运行不要勾选；开始后会自动清空。它不会解锁任何其他保护，也不会跳过"
    "预检；不勾选时如果存在历史未决动作，启动会被安全门阻断。"
)

_LAUNCH_SUMMARY_TEXT: str = (
    "开始前请再次核对：角色（只核对、不会自动切换）、场地/仪器组（程序会核对并按需"
    "切换）、退出策略、各回合道具策略与高级参数。点击顶部“开始自动拍卖”后表单会"
    "锁定；运行中仍可滚动查看状态，用顶部“停止”请求安全停止。"
)

_VALUATION_TAIL_TEXT: str = (
    "预算口径：预估价 = 估价模型输出的总价值分布均值 mean；切换估价配置档只改变"
    "报告统计量，不改变总价值分布，也不改变预算使用的 mean 口径。"
)

_BIDDING_TAIL_TEXT: str = (
    "公共预算（出价修正系数、出价修正值、特别关注藏品预算）不在此模型的私有参数"
    "内重复配置，只在“公共预算”区域设置一次。"
)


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


def _make_description_label(
    text: str, object_name: str, parent: QWidget
) -> QLabel:
    label: QLabel = WrappingLabel(text, parent)
    label.setObjectName(object_name)
    return label


def _make_form_layout(parent: QWidget) -> QFormLayout:
    form: QFormLayout = QFormLayout(parent)
    form.setContentsMargins(4, 4, 4, 4)
    form.setHorizontalSpacing(12)
    form.setVerticalSpacing(6)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
    form.setLabelAlignment(
        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
    )
    return form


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
    valuation_description_label: QLabel
    bidding_model_combo: QComboBox
    bidding_description_label: QLabel
    bidding_help_label: QLabel
    bidding_exit_small_grid_max_spin: QSpinBox
    bidding_exit_low_mean_max_spin: QSpinBox
    bidding_exit_street_premium_spin: QSpinBox
    bidding_exit_unknown_ratio_spin: QDoubleSpinBox
    dark_bid_percentage_spins: tuple[QSpinBox, ...]
    opening_h_ratio_spins: tuple[QDoubleSpinBox, ...]
    opening_h_probability_spins: tuple[QDoubleSpinBox, ...]
    opponent_scenario_probability_spins: tuple[QDoubleSpinBox, ...]
    bidding_first_raise_ratio_spin: QDoubleSpinBox
    bidding_high_extra_raise_ratio_spin: QDoubleSpinBox
    bidding_trend_weight_spin: QDoubleSpinBox

    # ── 公共预算 ───────────────────────────────────────────────────────────
    budget_ratio_spin: QDoubleSpinBox
    budget_offset_spin: QSpinBox
    special_budget_items: tuple[SpecialBudgetItem, ...]
    special_budget_spins: dict[int, QSpinBox]

    # ── 退出与逃跑 ─────────────────────────────────────────────────────────
    exit_strategy_combo: QComboBox
    exit_threshold_container: QWidget
    exit_threshold_spins: tuple[QSpinBox, ...]
    report_check_checkbox: QCheckBox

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
        root_layout: QVBoxLayout = QVBoxLayout(self)
        root_layout.setContentsMargins(12, 10, 12, 10)
        root_layout.setSpacing(8)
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
        panel.setProperty("card", "true")
        panel.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )
        self.status_panel = panel
        layout: QVBoxLayout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 10, 16, 10)
        layout.setSpacing(5)

        top_row: QHBoxLayout = QHBoxLayout()
        top_row.setSpacing(8)
        title: QLabel = QLabel("自动拍卖 · 运行状态", panel)
        title.setObjectName("auto_status_title_label")
        title.setProperty("role", "sectionTitle")
        top_row.addWidget(title)
        top_row.addStretch(1)

        self.start_button = QPushButton("开始自动拍卖", panel)
        self.start_button.setObjectName("auto_start_button")
        self.start_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.start_button.setAutoDefault(False)
        self.start_button.setDefault(False)
        self.start_button.setToolTip(
            "按当前表单配置开始自动拍卖（可聚焦后按空格/回车；运行中禁用防重复）"
        )
        self.start_button.setAccessibleName("开始自动拍卖")
        top_row.addWidget(self.start_button)

        self.stop_button = QPushButton("停止", panel)
        self.stop_button.setObjectName("auto_stop_button")
        self.stop_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.stop_button.setAutoDefault(False)
        self.stop_button.setDefault(False)
        self.stop_button.setToolTip("请求安全停止当前自动拍卖；停止中按钮置灰并显示“正在停止…”")
        self.stop_button.setAccessibleName("停止自动拍卖")
        top_row.addWidget(self.stop_button)
        layout.addLayout(top_row)

        grid: QGridLayout = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(1, 0)
        grid.setColumnStretch(3, 1)

        self.status_label = WrappingLabel(IDLE_STATUS, panel)
        self.status_label.setObjectName("auto_status_label")
        self.status_label.setAccessibleName("运行状态")
        grid.addWidget(_make_caption("运行状态：", "auto_status_caption", panel), 0, 0)
        grid.addWidget(self.status_label, 0, 1)

        self.phase_label = WrappingLabel("—", panel)
        self.phase_label.setObjectName("auto_phase_label")
        self.phase_label.setAccessibleName("当前阶段")
        grid.addWidget(_make_caption("阶段：", "auto_phase_caption", panel), 0, 2)
        grid.addWidget(self.phase_label, 0, 3)

        self.round_label = QLabel("—", panel)
        self.round_label.setObjectName("auto_round_label")
        self.round_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.round_label.setAccessibleName("当前回合")
        grid.addWidget(_make_caption("回合：", "auto_round_caption", panel), 0, 4)
        grid.addWidget(self.round_label, 0, 5)

        self.saved_label = QLabel("0", panel)
        self.saved_label.setObjectName("auto_saved_label")
        self.saved_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.saved_label.setAccessibleName("已保存局数")
        grid.addWidget(_make_caption("已保存局数：", "auto_saved_caption", panel), 0, 6)
        grid.addWidget(self.saved_label, 0, 7)

        self.end_reason_label = WrappingLabel("—", panel)
        self.end_reason_label.setObjectName("auto_end_reason_label")
        self.end_reason_label.setAccessibleName("结束原因")
        grid.addWidget(_make_caption("结束原因：", "auto_end_reason_caption", panel), 1, 0)
        grid.addWidget(self.end_reason_label, 1, 1, 1, 7)

        self.last_event_label = WrappingLabel(NO_EVENT_TEXT, panel)
        self.last_event_label.setObjectName("auto_last_event_label")
        self.last_event_label.setAccessibleName("最近事件 / 决策摘要")
        grid.addWidget(
            _make_caption("最近事件 / 决策摘要：", "auto_last_event_caption", panel),
            2,
            0,
        )
        grid.addWidget(self.last_event_label, 2, 1, 1, 7)

        self.error_label = WrappingLabel("", panel)
        self.error_label.setObjectName("auto_error_label")
        self.error_label.setAccessibleName("最后错误")
        error_caption: QLabel = _make_caption("最后错误：", "auto_error_caption", panel)
        error_caption.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )
        grid.addWidget(error_caption, 3, 0)
        grid.addWidget(self.error_label, 3, 1, 1, 7)
        layout.addLayout(grid)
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
        layout.setContentsMargins(2, 2, 10, 8)
        layout.setSpacing(6)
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

    # ------------------------------------------------------------------ 基础
    def _build_basic_section(self) -> None:
        section: CollapsibleSection = self._new_section(
            "basic", "一、基础设置（场地 / 角色 / 仪器组）"
        )
        section.add_widget(
            make_hint_label(_BASIC_HELP_TEXT, "basic_help_label", section.content)
        )
        holder: QWidget = QWidget(section.content)
        form: QFormLayout = _make_form_layout(holder)

        self.venue_combo = QComboBox(holder)
        self.venue_combo.setObjectName("venue_combo")
        self.venue_combo.setAccessibleName("拍卖会场（Venue）")
        for venue in self._venue_options:
            self.venue_combo.addItem(venue.value)
        self.venue_combo.setCurrentIndex(0)
        form.addRow("拍卖会场（Venue）：", self.venue_combo)

        self.assistant_combo = QComboBox(holder)
        self.assistant_combo.setObjectName("assistant_combo")
        self.assistant_combo.setAccessibleName("角色 / 助手（AssistantRole，必须显式选择）")
        self.assistant_combo.addItem("请选择角色…")
        for role in self._assistant_options:
            if role is not None:
                self.assistant_combo.addItem(role.value)
        self.assistant_combo.setCurrentIndex(0)
        form.addRow("角色 / 助手（AssistantRole）：", self.assistant_combo)

        self.instrument_group_combo = QComboBox(holder)
        self.instrument_group_combo.setObjectName("instrument_group_combo")
        self.instrument_group_combo.setAccessibleName("仪器组（InstrumentGroup）")
        for group in self._group_options:
            self.instrument_group_combo.addItem(group.value)
        self.instrument_group_combo.setCurrentIndex(0)
        form.addRow("仪器组（InstrumentGroup）：", self.instrument_group_combo)

        section.add_widget(holder)
        self.group_change_hint_label = make_hint_label(
            "", "group_change_hint_label", section.content
        )
        self.group_change_hint_label.setStyleSheet(
            "color: #9A5419; font-weight: 600;"
        )
        self.group_change_hint_label.setVisible(False)
        section.add_widget(self.group_change_hint_label)

    # ------------------------------------------------------------------ 模型
    def _build_models_section(self) -> None:
        section: CollapsibleSection = self._new_section(
            "models", "二、模型设置（估价 / 出价与高级参数）"
        )

        # ── 估价模型 ──────────────────────────────────────────────────
        valuation_box: QGroupBox = QGroupBox("估价模型与配置档", section.content)
        valuation_box.setObjectName("valuation_group")
        valuation_layout: QVBoxLayout = QVBoxLayout(valuation_box)
        valuation_layout.setContentsMargins(10, 12, 10, 10)
        valuation_layout.setSpacing(6)

        valuation_holder: QWidget = QWidget(valuation_box)
        valuation_form: QFormLayout = _make_form_layout(valuation_holder)
        self.valuation_model_combo = QComboBox(valuation_holder)
        self.valuation_model_combo.setObjectName("valuation_model_combo")
        self.valuation_model_combo.setAccessibleName("估价模型（来自模型目录）")
        for info in self._valuation_models:
            self.valuation_model_combo.addItem(info.display_name)
        self.valuation_model_combo.setCurrentIndex(0)
        valuation_form.addRow("估价模型：", self.valuation_model_combo)

        self.valuation_config_combo = QComboBox(valuation_holder)
        self.valuation_config_combo.setObjectName("valuation_config_combo")
        self.valuation_config_combo.setAccessibleName("估价配置档（来自模型目录）")
        initial_model: ValuationModelInfo = self._valuation_models[0]
        self._config_options = initial_model.configs
        for option in initial_model.configs:
            self.valuation_config_combo.addItem(option.display_name)
        self.valuation_config_combo.setCurrentIndex(
            self._default_config_index(initial_model)
        )
        valuation_form.addRow("估价配置档：", self.valuation_config_combo)
        valuation_layout.addWidget(valuation_holder)

        self.valuation_description_label = _make_description_label(
            "", "valuation_description_label", valuation_box
        )
        valuation_layout.addWidget(self.valuation_description_label)
        section.add_widget(valuation_box)

        # ── 出价模型 ──────────────────────────────────────────────────
        bidding_box: QGroupBox = QGroupBox("出价模型", section.content)
        bidding_box.setObjectName("bidding_group")
        bidding_layout: QVBoxLayout = QVBoxLayout(bidding_box)
        bidding_layout.setContentsMargins(10, 12, 10, 10)
        bidding_layout.setSpacing(6)
        bidding_holder: QWidget = QWidget(bidding_box)
        bidding_form: QFormLayout = _make_form_layout(bidding_holder)
        self.bidding_model_combo = QComboBox(bidding_holder)
        self.bidding_model_combo.setObjectName("bidding_model_combo")
        self.bidding_model_combo.setAccessibleName("出价模型（来自模型目录）")
        for info in self._bidding_models:
            self.bidding_model_combo.addItem(info.display_name)
        self.bidding_model_combo.setCurrentIndex(0)
        bidding_form.addRow("出价模型：", self.bidding_model_combo)
        bidding_layout.addWidget(bidding_holder)
        self.bidding_description_label = _make_description_label(
            "", "bidding_description_label", bidding_box
        )
        bidding_layout.addWidget(self.bidding_description_label)
        section.add_widget(bidding_box)

        # ── 出价模型高级参数（目录默认值，可折叠）──────────────────────
        advanced: CollapsibleSection = CollapsibleSection(
            key="bidding_advanced",
            title="出价模型高级参数（11 项私有设置；默认取目录 default_settings，点击展开 / 收起）",
            expanded=False,
            parent=section.content,
        )
        self.sections["bidding_advanced"] = advanced
        section.add_widget(advanced)
        self._build_advanced_parameters(advanced)

    def _build_advanced_parameters(self, advanced: CollapsibleSection) -> None:
        default_model: BiddingModelInfo = self._bidding_models[0]
        defaults: BiddingSettingsDraft = BiddingSettingsDraft.from_settings(
            default_model.default_settings
        )
        self.bidding_help_label = make_hint_label(
            _ADVANCED_HELP_TEXT, "bidding_help_label", advanced.content
        )
        advanced.add_widget(self.bidding_help_label)

        # 1) 退出建议 4 项
        exit_group: QGroupBox = QGroupBox("退出建议参数（4 项）", advanced.content)
        exit_group.setObjectName("bidding_exit_group")
        exit_layout: QVBoxLayout = QVBoxLayout(exit_group)
        exit_layout.setContentsMargins(10, 12, 10, 10)
        exit_layout.setSpacing(4)
        exit_holder: QWidget = QWidget(exit_group)
        exit_form: QFormLayout = _make_form_layout(exit_holder)
        self.bidding_exit_small_grid_max_spin = _make_int_spin(
            exit_holder,
            object_name="bidding_exit_small_grid_max_spin",
            minimum=0,
            maximum=10_000_000,
            value=defaults.exit_small_grid_max,
            accessible_name="退出建议：小格阈值（非负整数）",
        )
        exit_form.addRow("小格阈值（非负 int）：", self.bidding_exit_small_grid_max_spin)
        self.bidding_exit_low_mean_max_spin = _make_int_spin(
            exit_holder,
            object_name="bidding_exit_low_mean_max_spin",
            minimum=0,
            maximum=50_000_000,
            value=defaults.exit_low_mean_max,
            accessible_name="退出建议：低均价阈值（非负整数）",
            single_step=10_000,
            group_separator=True,
        )
        exit_form.addRow(
            "低均价阈值（非负 int）：", self.bidding_exit_low_mean_max_spin
        )
        self.bidding_exit_street_premium_spin = _make_int_spin(
            exit_holder,
            object_name="bidding_exit_street_premium_spin",
            minimum=0,
            maximum=50_000_000,
            value=defaults.exit_street_premium,
            accessible_name="退出建议：街头溢价（非负整数）",
            single_step=10_000,
            group_separator=True,
        )
        exit_form.addRow(
            "街头溢价（非负 int）：", self.bidding_exit_street_premium_spin
        )
        self.bidding_exit_unknown_ratio_spin = _make_float_spin(
            exit_holder,
            object_name="bidding_exit_unknown_ratio_spin",
            minimum=0.0,
            maximum=1.0,
            value=defaults.exit_unknown_ratio,
            decimals=3,
            single_step=0.01,
            accessible_name="退出建议：未知比例（0~1）",
        )
        exit_form.addRow(
            "未知比例（0~1）：", self.bidding_exit_unknown_ratio_spin
        )
        exit_layout.addWidget(exit_holder)
        exit_layout.addWidget(
            make_hint_label(
                _ADVANCED_EXIT_HELP_TEXT,
                "bidding_exit_help_label",
                exit_group,
            )
        )
        advanced.add_widget(exit_group)

        # 2) 天黑了 R1~R6 固定比例 6 项
        dark_group: QGroupBox = QGroupBox(
            "“天黑了”固定出价比例（R1~R6，6 项）", advanced.content
        )
        dark_group.setObjectName("bidding_dark_group")
        dark_layout: QVBoxLayout = QVBoxLayout(dark_group)
        dark_layout.setContentsMargins(10, 12, 10, 10)
        dark_layout.setSpacing(4)
        dark_grid: QGridLayout = QGridLayout()
        dark_grid.setContentsMargins(4, 4, 4, 4)
        dark_grid.setHorizontalSpacing(10)
        dark_grid.setVerticalSpacing(4)
        dark_: list[QSpinBox] = []
        for index in range(6):
            round_no: int = index + 1
            dark_grid.addWidget(
                _make_caption(f"R{round_no}", f"bidding_dark_caption_r{round_no}", dark_group),
                0,
                index,
            )
            spin: QSpinBox = _make_int_spin(
                dark_group,
                object_name=f"bidding_dark_percentage_r{round_no}_spin",
                minimum=1,
                maximum=100,
                value=defaults.dark_bid_percentages[index],
                accessible_name=f"天黑了 R{round_no} 固定出价比例（1~100 的整数百分比）",
                suffix=" %",
            )
            dark_.append(spin)
            dark_grid.addWidget(spin, 1, index)
        self.dark_bid_percentage_spins = tuple(dark_)
        dark_layout.addLayout(dark_grid)
        dark_layout.addWidget(
            make_hint_label(
                _ADVANCED_DARK_HELP_TEXT,
                "bidding_dark_help_label",
                dark_group,
            )
        )
        advanced.add_widget(dark_group)

        # 3) R1 对手 H 三档比例 3 项
        ratio_group: QGroupBox = QGroupBox(
            "R1 对手最高价 H 三档比例（低 / 中 / 高，3 项）", advanced.content
        )
        ratio_group.setObjectName("bidding_opening_ratio_group")
        ratio_layout: QVBoxLayout = QVBoxLayout(ratio_group)
        ratio_layout.setContentsMargins(10, 12, 10, 10)
        ratio_layout.setSpacing(4)
        ratio_grid: QGridLayout = QGridLayout()
        ratio_grid.setContentsMargins(4, 4, 4, 4)
        ratio_grid.setHorizontalSpacing(10)
        ratio_grid.setVerticalSpacing(4)
        ratio_grid.addWidget(_make_caption("档位", "bidding_ratio_caption_0", ratio_group), 0, 0)
        ratios: list[QDoubleSpinBox] = []
        for index, tier in enumerate(("低档", "中档", "高档")):
            ratio_grid.addWidget(
                _make_caption(tier, f"bidding_ratio_caption_{index + 1}", ratio_group),
                0,
                index + 1,
            )
            spin_ratio: QDoubleSpinBox = _make_float_spin(
                ratio_group,
                object_name=f"bidding_opening_h_ratio_{index + 1}_spin",
                minimum=0.0,
                maximum=100.0,
                value=defaults.opening_h_ratios[index],
                decimals=3,
                single_step=0.01,
                accessible_name=f"R1 对手 H 三档比例（{tier}，非负且非递减）",
            )
            ratios.append(spin_ratio)
            ratio_grid.addWidget(spin_ratio, 1, index + 1)
        self.opening_h_ratio_spins = tuple(ratios)
        ratio_layout.addLayout(ratio_grid)
        ratio_layout.addWidget(
            make_hint_label(
                _ADVANCED_RATIO_HELP_TEXT,
                "bidding_ratio_help_label",
                ratio_group,
            )
        )
        advanced.add_widget(ratio_group)

        # 4) 对手 H 三档概率 3+3 项
        probability_group: QGroupBox = QGroupBox(
            "对手 H 三档概率（R1 与 R2+，各 3 项）", advanced.content
        )
        probability_group.setObjectName("bidding_probability_group")
        probability_layout: QVBoxLayout = QVBoxLayout(probability_group)
        probability_layout.setContentsMargins(10, 12, 10, 10)
        probability_layout.setSpacing(4)
        probability_grid: QGridLayout = QGridLayout()
        probability_grid.setContentsMargins(4, 4, 4, 4)
        probability_grid.setHorizontalSpacing(10)
        probability_grid.setVerticalSpacing(4)
        probability_grid.addWidget(
            _make_caption("三档", "bidding_probability_caption_0", probability_group),
            0,
            0,
        )
        for index, tier in enumerate(("低档", "中档", "高档")):
            probability_grid.addWidget(
                _make_caption(
                    tier, f"bidding_probability_caption_{index + 1}", probability_group
                ),
                0,
                index + 1,
            )
        probability_grid.addWidget(
            _make_caption("R1 对手 H", "bidding_probability_caption_r1", probability_group),
            1,
            0,
        )
        opening_probabilities: list[QDoubleSpinBox] = []
        for index in range(3):
            spin_p1: QDoubleSpinBox = _make_float_spin(
                probability_group,
                object_name=f"bidding_opening_h_probability_{index + 1}_spin",
                minimum=0.001,
                maximum=1.0,
                value=defaults.opening_h_probabilities[index],
                decimals=3,
                single_step=0.01,
                accessible_name=f"R1 对手 H 三档概率第 {index + 1} 档（(0,1]，三档和为 1）",
            )
            opening_probabilities.append(spin_p1)
            probability_grid.addWidget(spin_p1, 1, index + 1)
        probability_grid.addWidget(
            _make_caption("R2+ 对手 H", "bidding_probability_caption_r2plus", probability_group),
            2,
            0,
        )
        opponent_probabilities: list[QDoubleSpinBox] = []
        for index in range(3):
            spin_p2: QDoubleSpinBox = _make_float_spin(
                probability_group,
                object_name=f"bidding_opponent_scenario_probability_{index + 1}_spin",
                minimum=0.001,
                maximum=1.0,
                value=defaults.opponent_scenario_probabilities[index],
                decimals=3,
                single_step=0.01,
                accessible_name=f"R2+ 对手 H 三档概率第 {index + 1} 档（(0,1]，三档和为 1）",
            )
            opponent_probabilities.append(spin_p2)
            probability_grid.addWidget(spin_p2, 2, index + 1)
        self.opening_h_probability_spins = tuple(opening_probabilities)
        self.opponent_scenario_probability_spins = tuple(opponent_probabilities)
        probability_layout.addLayout(probability_grid)
        probability_layout.addWidget(
            make_hint_label(
                _ADVANCED_PROBABILITY_HELP_TEXT,
                "bidding_probability_help_label",
                probability_group,
            )
        )
        advanced.add_widget(probability_group)

        # 5) 加价与趋势 3 项
        raise_group: QGroupBox = QGroupBox(
            "加价与趋势参数（非负小数，3 项）", advanced.content
        )
        raise_group.setObjectName("bidding_raise_group")
        raise_layout: QVBoxLayout = QVBoxLayout(raise_group)
        raise_layout.setContentsMargins(10, 12, 10, 10)
        raise_layout.setSpacing(4)
        raise_holder: QWidget = QWidget(raise_group)
        raise_form: QFormLayout = _make_form_layout(raise_holder)
        self.bidding_first_raise_ratio_spin = _make_float_spin(
            raise_holder,
            object_name="bidding_first_raise_ratio_spin",
            minimum=0.0,
            maximum=100.0,
            value=defaults.first_raise_ratio,
            decimals=3,
            single_step=0.01,
            accessible_name="仅一次历史出价时的加价比例（非负）",
        )
        raise_form.addRow(
            "仅一次历史出价时的加价比例：", self.bidding_first_raise_ratio_spin
        )
        self.bidding_high_extra_raise_ratio_spin = _make_float_spin(
            raise_holder,
            object_name="bidding_high_extra_raise_ratio_spin",
            minimum=0.0,
            maximum=100.0,
            value=defaults.high_extra_raise_ratio,
            decimals=3,
            single_step=0.01,
            accessible_name="高场景额外加价比例（非负）",
        )
        raise_form.addRow(
            "高场景额外加价比例：", self.bidding_high_extra_raise_ratio_spin
        )
        self.bidding_trend_weight_spin = _make_float_spin(
            raise_holder,
            object_name="bidding_trend_weight_spin",
            minimum=0.0,
            maximum=100.0,
            value=defaults.trend_weight,
            decimals=3,
            single_step=0.01,
            accessible_name="趋势外推权重（非负）",
        )
        raise_form.addRow("趋势外推权重：", self.bidding_trend_weight_spin)
        raise_layout.addWidget(raise_holder)
        raise_layout.addWidget(
            make_hint_label(
                _ADVANCED_RAISE_HELP_TEXT,
                "bidding_raise_help_label",
                raise_group,
            )
        )
        advanced.add_widget(raise_group)

    # ------------------------------------------------------------------ 预算
    def _build_budget_section(self) -> None:
        section: CollapsibleSection = self._new_section(
            "budget", "三、公共预算（修正系数 / 修正值 / 特别关注藏品预算）"
        )
        section.add_widget(
            make_hint_label(
                _BUDGET_FORMULA_TEXT, "budget_formula_label", section.content
            )
        )

        budget_box: QGroupBox = QGroupBox(
            "通用预算修正（只在此处配置，不进入任何模型私有参数）",
            section.content,
        )
        budget_box.setObjectName("budget_group")
        budget_layout: QVBoxLayout = QVBoxLayout(budget_box)
        budget_layout.setContentsMargins(10, 12, 10, 10)
        budget_layout.setSpacing(4)
        holder: QWidget = QWidget(budget_box)
        form: QFormLayout = _make_form_layout(holder)

        self.budget_ratio_spin = _make_float_spin(
            holder,
            object_name="budget_ratio_spin",
            minimum=-50.0,
            maximum=50.0,
            value=0.0,
            decimals=2,
            single_step=0.5,
            accessible_name="出价修正系数（%），-50.0~50.0，映射为 budget_ratio=百分数/100",
            suffix=" %",
            minimum_width=140,
        )
        form.addRow("出价修正系数（%）：", self.budget_ratio_spin)
        form.addRow(
            make_hint_label(
                _BUDGET_RATIO_HELP_TEXT, "budget_ratio_help_label", holder
            ),
        )

        self.budget_offset_spin = _make_int_spin(
            holder,
            object_name="budget_offset_spin",
            minimum=-500_000,
            maximum=500_000,
            value=0,
            accessible_name="出价修正值（整数 -500000~500000）",
            single_step=1_000,
            group_separator=True,
            minimum_width=170,
        )
        form.addRow("出价修正值：", self.budget_offset_spin)
        form.addRow(
            make_hint_label(
                _BUDGET_OFFSET_HELP_TEXT, "budget_offset_help_label", holder
            ),
        )
        budget_layout.addWidget(holder)
        section.add_widget(budget_box)

        special_group: QGroupBox = QGroupBox(
            "特别关注藏品预算（六项；按图鉴正式名称 + item_id，按此顺序）",
            section.content,
        )
        special_group.setObjectName("special_budget_group")
        special_layout: QVBoxLayout = QVBoxLayout(special_group)
        special_layout.setContentsMargins(10, 12, 10, 10)
        special_layout.setSpacing(4)
        special_layout.addWidget(
            make_hint_label(
                _SPECIAL_BUDGET_HELP_TEXT,
                "special_budget_help_label",
                special_group,
            )
        )
        special_holder: QWidget = QWidget(special_group)
        special_form: QFormLayout = _make_form_layout(special_holder)
        for item in self.special_budget_items:
            spin: QSpinBox = _make_int_spin(
                special_holder,
                object_name=f"special_budget_{item.item_id}_spin",
                minimum=0,
                maximum=item.maximum,
                value=0,
                accessible_name=(
                    f"{item.label} 特别关注藏品预算（0~{item.maximum:,}）"
                ),
                single_step=10_000,
                group_separator=True,
                minimum_width=180,
            )
            self.special_budget_spins[item.item_id] = spin
            special_form.addRow(
                f"{item.label}（上限 {item.maximum:,}）：", spin
            )
        special_layout.addWidget(special_holder)
        section.add_widget(special_group)

    # ------------------------------------------------------------------ 退出
    def _build_exit_section(self) -> None:
        section: CollapsibleSection = self._new_section(
            "exit", "四、退出策略与逃跑判定"
        )
        holder: QWidget = QWidget(section.content)
        form: QFormLayout = _make_form_layout(holder)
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
        form.addRow("退出策略：", self.exit_strategy_combo)
        section.add_widget(holder)
        section.add_widget(
            make_hint_label(_EXIT_HELP_TEXT, "exit_help_label", section.content)
        )

        # 六回合阈值（仅 THRESHOLD_PER_ROUND 显示/启用）
        self.exit_threshold_container = QWidget(section.content)
        self.exit_threshold_container.setObjectName("exit_threshold_container")
        threshold_layout: QVBoxLayout = QVBoxLayout(self.exit_threshold_container)
        threshold_layout.setContentsMargins(8, 4, 8, 4)
        threshold_layout.setSpacing(4)
        threshold_layout.addWidget(
            make_hint_label(
                _EXIT_THRESHOLD_HELP_TEXT,
                "exit_threshold_help_label",
                self.exit_threshold_container,
            )
        )
        threshold_grid: QGridLayout = QGridLayout()
        threshold_grid.setContentsMargins(4, 2, 4, 2)
        threshold_grid.setHorizontalSpacing(10)
        threshold_grid.setVerticalSpacing(4)
        spins: list[QSpinBox] = []
        for index in range(6):
            round_no: int = index + 1
            threshold_grid.addWidget(
                _make_caption(
                    f"R{round_no} 阈值", f"exit_threshold_caption_r{round_no}", self.exit_threshold_container
                ),
                0,
                index,
            )
            spin_threshold: QSpinBox = _make_int_spin(
                self.exit_threshold_container,
                object_name=f"exit_threshold_r{round_no}",
                minimum=0,
                maximum=50_000_000,
                value=0,
                accessible_name=(
                    f"R{round_no} 退出阈值（0~50,000,000；严格小于才退出；0 = 不设限）"
                ),
                single_step=10_000,
                group_separator=True,
                minimum_width=150,
            )
            spins.append(spin_threshold)
            threshold_grid.addWidget(spin_threshold, 1, index)
        self.exit_threshold_spins = tuple(spins)
        threshold_layout.addLayout(threshold_grid)
        section.add_widget(self.exit_threshold_container)

        # 逃跑判定（举报核查）
        report_group: QGroupBox = QGroupBox("逃跑判定（举报核查）", section.content)
        report_group.setObjectName("report_group")
        report_layout: QVBoxLayout = QVBoxLayout(report_group)
        report_layout.setContentsMargins(10, 12, 10, 10)
        report_layout.setSpacing(4)
        self.report_check_checkbox = QCheckBox(
            "启用举报逃跑判定（通过举报界面读取其他玩家等级；默认关闭）",
            report_group,
        )
        self.report_check_checkbox.setObjectName("report_check_checkbox")
        self.report_check_checkbox.setChecked(False)
        self.report_check_checkbox.setAccessibleName(
            "启用举报逃跑判定（默认关闭；会打开举报页，有耗时）"
        )
        self.report_check_checkbox.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        report_layout.addWidget(self.report_check_checkbox)
        report_layout.addWidget(
            make_hint_label(
                _REPORT_HELP_TEXT, "report_help_label", report_group
            )
        )
        section.add_widget(report_group)

    # ------------------------------------------------------------------ 道具
    def _build_instruments_section(self) -> None:
        section: CollapsibleSection = self._new_section(
            "instruments", "五、道具策略（R1~R5；R6 固定不使用道具）"
        )
        section.add_widget(
            make_hint_label(
                _INSTRUMENTS_HELP_TEXT, "instruments_help_label", section.content
            )
        )
        section.add_widget(
            make_hint_label(
                _CONDITION_HELP_TEXT, "condition_help_label", section.content
            )
        )

        initial_group: InstrumentGroup = self._group_options[0]
        self.round_tabs = QTabWidget(section.content)
        self.round_tabs.setObjectName("round_tabs")
        self.round_tabs.setAccessibleName("R1~R5 道具策略（不含 R6 道具页）")
        self.round_tabs.setUsesScrollButtons(False)
        panels: list[RoundPolicyPanel] = []
        for round_no in range(1, 6):
            panel: RoundPolicyPanel = RoundPolicyPanel(
                round_no, initial_group, self.round_tabs
            )
            panels.append(panel)
            self.round_tabs.addTab(panel, f"R{round_no} 道具策略")
        self.round_panels = tuple(panels)
        section.add_widget(self.round_tabs)

    # ------------------------------------------------------------------ 启动
    def _build_launch_section(self) -> None:
        section: CollapsibleSection = self._new_section(
            "launch", "六、启动确认（一次性显式确认，默认不勾选）"
        )
        section.add_widget(
            make_hint_label(
                _LAUNCH_SUMMARY_TEXT, "launch_summary_label", section.content
            )
        )
        self.pending_clear_checkbox = QCheckBox(
            "我已核对游戏现状，允许清除历史未决动作（仅本次）", section.content
        )
        self.pending_clear_checkbox.setObjectName("auto_pending_clear_checkbox")
        self.pending_clear_checkbox.setChecked(False)
        self.pending_clear_checkbox.setAccessibleName(
            "我已核对游戏现状，允许清除历史未决动作（仅本次）"
        )
        self.pending_clear_checkbox.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        section.add_widget(self.pending_clear_checkbox)
        section.add_widget(
            make_hint_label(
                _LAUNCH_HELP_TEXT, "pending_clear_help_label", section.content
            )
        )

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
        self.valuation_config_combo.currentIndexChanged.connect(
            self._on_valuation_config_changed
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
            self.group_change_hint_label.setText(_GROUP_HINT_NONE)
        self.group_change_hint_label.setVisible(True)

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

    def _on_valuation_config_changed(self, index: int) -> None:
        _ = index
        if self._loading or self._updating_valuation:
            return
        self._refresh_valuation_description()

    def _on_bidding_model_changed(self, index: int) -> None:
        _ = index
        if self._loading:
            return
        self._refresh_bidding_description()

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

    # ------------------------------------------------------------------ 描述
    def _refresh_valuation_description(self) -> None:
        info: ValuationModelInfo | None = self._current_valuation_model()
        if info is None:
            self.valuation_description_label.setText("未选择估价模型。")
            return
        lines: list[str] = [
            f"模型：{info.display_name}（model_id={info.model_id}）",
            info.description,
        ]
        option: ValuationConfigOption | None = self._current_valuation_config()
        if option is not None:
            config: ValuationConfig = option.config
            estimator: PointEstimator = config.report.point_estimator
            estimator_text: str = (
                "均值 mean"
                if estimator is PointEstimator.MEAN
                else "分位数 quantile"
            )
            default_note: str = "，默认档" if option.is_default else ""
            lines.extend(
                [
                    "",
                    f"当前配置档：{option.display_name}（name={option.name}{default_note}）",
                    option.description,
                    (
                        f"报告统计口径：{estimator_text}"
                        f"（point_estimator={estimator.value}，"
                        f"quantile={config.report.quantile:g}）"
                    ),
                    (
                        f"报告估值范围：{config.bounds.min_estimate:,}"
                        f" ~ {config.bounds.max_estimate:,}"
                    ),
                    f"校准版本：{config.prior.calibration_version}",
                ]
            )
        lines.extend(["", _VALUATION_TAIL_TEXT])
        self.valuation_description_label.setText("\n".join(lines))

    def _refresh_bidding_description(self) -> None:
        info: BiddingModelInfo | None = self._current_bidding_model()
        if info is None:
            self.bidding_description_label.setText("未选择出价模型。")
            return
        text: str = (
            f"模型：{info.display_name}（model_id={info.model_id}）\n"
            f"{info.description}\n\n{_BIDDING_TAIL_TEXT}"
        )
        self.bidding_description_label.setText(text)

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
        """是否已勾选“我已核对游戏现状，允许清除历史未决动作（仅本次）”。"""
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
        - 概率和、三档比例非递减等跨字段/数值合法性由 ``build_run_config`` 判定；
        - ``special_item_budgets`` 恒按目录顺序传六项（0 也传；builder 只保留非零）；
        - ``round_instrument_policies`` 恒为 6 项，R6 恒 ``no_instrument()``；
        - 非阈值退出策略固定 ``round_exit_thresholds=(0,0,0,0,0,0)``。
        """
        assistant: AssistantRole | None = self._current_assistant()
        if assistant is None:
            raise AutoFormError(
                "请先选择角色（助手）：角色只核对、不会自动切换；"
                "未选择角色时不能开始自动拍卖。"
            )
        venue: Venue | None = self._current_venue()
        if venue is None:
            raise AutoFormError("请选择有效的拍卖会场（Venue）。")
        group: InstrumentGroup | None = self._current_group()
        if group is None:
            raise AutoFormError("请选择有效的仪器组（InstrumentGroup）。")
        valuation_model: ValuationModelInfo | None = self._current_valuation_model()
        if valuation_model is None:
            raise AutoFormError("请选择有效的估价模型。")
        valuation_option: ValuationConfigOption | None = (
            self._current_valuation_config()
        )
        if valuation_option is None:
            raise AutoFormError("请选择有效的估价配置档。")
        bidding_model: BiddingModelInfo | None = self._current_bidding_model()
        if bidding_model is None:
            raise AutoFormError("请选择有效的出价模型。")
        exit_strategy: ExitStrategy | None = self._current_exit_strategy()
        if exit_strategy is None:
            raise AutoFormError("请选择有效的退出策略。")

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

        settings: BiddingSettingsDraft = BiddingSettingsDraft(
            exit_small_grid_max=self.bidding_exit_small_grid_max_spin.value(),
            exit_low_mean_max=self.bidding_exit_low_mean_max_spin.value(),
            exit_street_premium=self.bidding_exit_street_premium_spin.value(),
            exit_unknown_ratio=float(self.bidding_exit_unknown_ratio_spin.value()),
            dark_bid_percentages=tuple(
                spin.value() for spin in self.dark_bid_percentage_spins
            ),
            opening_h_ratios=tuple(
                float(spin.value()) for spin in self.opening_h_ratio_spins
            ),
            opening_h_probabilities=tuple(
                float(spin.value()) for spin in self.opening_h_probability_spins
            ),
            opponent_scenario_probabilities=tuple(
                float(spin.value())
                for spin in self.opponent_scenario_probability_spins
            ),
            first_raise_ratio=float(self.bidding_first_raise_ratio_spin.value()),
            high_extra_raise_ratio=float(
                self.bidding_high_extra_raise_ratio_spin.value()
            ),
            trend_weight=float(self.bidding_trend_weight_spin.value()),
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
            max_games=0,
            required_min_assets=0,
        )

    # ======================================================================
    # 公开 API：运行状态转发
    # ======================================================================
    def set_running_state(self, running: bool, stopping: bool = False) -> None:
        """运行中锁定全部表单；恢复时重新计算联动置灰状态（可重复调用）。

        - ``running=True``：禁用滚动内容根容器（所有表单控件 ``isEnabled()``
          为 False，含 R1~R5 标签、模型、预算、高级参数、启动确认勾选）；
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
