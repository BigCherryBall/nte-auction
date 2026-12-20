"""P6“对局数据”标签页：只读历史筛选、分页列表、完整详情与真值藏品统计。

- 只通过 :class:`HistoryService` 读取历史（不导入具体 ``SqliteGameStore``）；只读，
  不写数据库、不控制运行；
- 查询在 UI 线程同步执行（本地 SQLite 只读查询）；
- 构造后自动执行一次全量刷新（异常在页内展示为错误态，不向调用方抛出）；主窗口可
  在切到本页或运行结束后调用 :meth:`HistoryPage.refresh`；
- 按钮“查询”才把表单草稿应用到已生效筛选；“上一页/下一页/每页条数/刷新”始终沿用
  已生效筛选，不套用未提交的表单改动；点击“查询”或“重置”回到第 1 页；
- 列表查询失败 → ``error_label`` 显示“查询历史失败：…”，清空列表/藏品统计并显示
  “查询失败”（与空结果“没有符合条件的对局”严格区分）；藏品统计失败单独显示在
  ``occurrences_label``，不清空列表；详情失败在 ``error_label`` 显示并保留下方列表。

可测试的 ``objectName``：
``history_page`` / ``history_filter`` / ``finished_from_date`` / ``finished_to_date`` /
``started_from_date`` / ``started_to_date`` / ``venue_combo`` / ``assistant_combo`` /
``box_combo`` / ``buff_combo`` / ``outcome_combo`` / ``valuation_model_combo`` /
``valuation_config_combo`` / ``bidding_model_combo`` / ``deal_price_min_edit`` /
``deal_price_max_edit`` / ``actual_value_min_edit`` / ``actual_value_max_edit`` /
``profit_loss_min_edit`` / ``profit_loss_max_edit`` / ``query_button`` /
``reset_button`` / ``refresh_button`` / ``error_label`` / ``summary_label`` /
``page_size_combo`` / ``previous_button`` / ``next_button`` / ``table`` /
``detail_browser`` / ``occurrences_table`` / ``occurrences_label``。
"""

from __future__ import annotations

from datetime import date, datetime

from PySide6.QtCore import QDate, QItemSelectionModel, QModelIndex, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateEdit,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from nte_auction.app.history import (
    FilterOption,
    HistoryFilterDraft,
    HistoryFilterError,
    HistoryFilterOptions,
    HistoryService,
    IntDraft,
    parse_optional_int,
)
from nte_auction.domain.enums import BoxType, Venue
from nte_auction.domain.records import GameRecord
from nte_auction.models.bidding import AssistantRole
from nte_auction.models.contracts import FieldBuff
from nte_auction.storage import GameFilter, GamePage, HistoryOutcome, ItemOccurrence
from nte_auction.ui.presenters import (
    GAME_TABLE_HEADERS,
    OCCURRENCE_TABLE_HEADERS,
    game_table_cells,
    occurrence_table_cells,
    outcome_label,
    render_game_detail,
    render_notice,
    short_option_label,
)

DEFAULT_PAGE_SIZE: int = 20
PAGE_SIZE_OPTIONS: tuple[int, ...] = (20, 50, 100)
UNSET_DATE: date = date(1900, 1, 1)
DATE_EDIT_FORMAT: str = "yyyy-MM-dd"
UNSET_DATE_TEXT: str = "不限"

EMPTY_RESULT_TEXT: str = "没有符合条件的对局"
NO_OCCURRENCES_TEXT: str = "无真值藏品"
OCCURRENCES_UNAVAILABLE_TEXT: str = "藏品统计未加载"
SUMMARY_ERROR_TEXT: str = "查询失败"
DETAIL_PLACEHOLDER_TEXT: str = "请在上方列表中选择一局，查看完整结构化详情。"
DETAIL_EMPTY_RESULT_TEXT: str = "没有符合条件的对局；调整筛选条件后重新查询。"
QUERY_ERROR_PREFIX: str = "查询历史失败："
DETAIL_ERROR_PREFIX: str = "读取对局详情失败："
DETAIL_RENDER_ERROR_PREFIX: str = "展示对局详情失败："
OCCURRENCES_ERROR_PREFIX: str = "藏品统计失败："
FILTER_ERROR_PREFIX: str = "筛选条件有误："

_MUTED_COLOR: str = "#5b6b7c"
_ERROR_COLOR: str = "#b42318"
_VALUATION_COLUMN: int = GAME_TABLE_HEADERS.index("估价模型 / 配置")
_BIDDING_COLUMN: int = GAME_TABLE_HEADERS.index("出价模型")
_RESULT_COLUMN: int = GAME_TABLE_HEADERS.index("结果")
_RIGHT_ALIGNED_COLUMNS: tuple[int, ...] = (
    GAME_TABLE_HEADERS.index("成交价"),
    GAME_TABLE_HEADERS.index("实际价值"),
    GAME_TABLE_HEADERS.index("收益"),
    GAME_TABLE_HEADERS.index("回合"),
)
_OCCURRENCE_NAME_COLUMN: int = OCCURRENCE_TABLE_HEADERS.index("藏品名称")


def _describe_error(exc: Exception) -> str:
    """用户可读错误文本：优先异常消息，空消息回退到异常类型名。"""
    message: str = str(exc).strip()
    if message:
        return message
    return type(exc).__name__


def _option_label(options: tuple[FilterOption, ...], value: str) -> str:
    """模型显示标签：模型目录选项里有就用其 label，否则回退存储的稳定 ID。"""
    for option in options:
        if option.value == value:
            return option.label
    return value


class HistoryPage(QWidget):
    """“对局数据”只读页面：筛选表单 + 列表/分页 + 详情 + 真值藏品统计。"""

    # ---- 服务与状态
    _service: HistoryService
    _options: HistoryFilterOptions
    _active_filter: GameFilter
    _page_index: int
    _page_size: int
    _total: int
    _page_count: int
    _populating: bool

    # ---- 下拉框并行取值表（按索引取，避免依赖 Qt 弱类型 userData）
    _venue_values: tuple[Venue | None, ...]
    _assistant_values: tuple[AssistantRole | None, ...]
    _box_values: tuple[BoxType | None, ...]
    _buff_values: tuple[FieldBuff | None, ...]
    _outcome_values: tuple[HistoryOutcome | None, ...]
    _valuation_model_values: tuple[str | None, ...]
    _valuation_config_values: tuple[str | None, ...]
    _bidding_model_values: tuple[str | None, ...]

    # ---- 控件
    _filter_group: QGroupBox
    _finished_from_date: QDateEdit
    _finished_to_date: QDateEdit
    _started_from_date: QDateEdit
    _started_to_date: QDateEdit
    _venue_combo: QComboBox
    _assistant_combo: QComboBox
    _box_combo: QComboBox
    _buff_combo: QComboBox
    _outcome_combo: QComboBox
    _valuation_model_combo: QComboBox
    _valuation_config_combo: QComboBox
    _bidding_model_combo: QComboBox
    _deal_price_min_edit: QLineEdit
    _deal_price_max_edit: QLineEdit
    _actual_value_min_edit: QLineEdit
    _actual_value_max_edit: QLineEdit
    _profit_loss_min_edit: QLineEdit
    _profit_loss_max_edit: QLineEdit
    _query_button: QPushButton
    _reset_button: QPushButton
    _refresh_button: QPushButton
    _error_label: QLabel
    _summary_label: QLabel
    _page_size_combo: QComboBox
    _previous_button: QPushButton
    _next_button: QPushButton
    _table: QTableWidget
    _detail_browser: QTextBrowser
    _occurrences_table: QTableWidget
    _occurrences_label: QLabel
    _field_widgets: dict[str, QWidget]

    def __init__(
        self,
        service: HistoryService,
        options: HistoryFilterOptions,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        if not isinstance(options, HistoryFilterOptions):
            raise TypeError("options 必须是 HistoryFilterOptions")
        self._service = service
        self._options = options
        self._active_filter = GameFilter()
        self._page_index = 0
        self._page_size = DEFAULT_PAGE_SIZE
        self._total = 0
        self._page_count = 0
        self._populating = False

        self._venue_values = ()
        self._assistant_values = ()
        self._box_values = ()
        self._buff_values = ()
        self._outcome_values = ()
        self._valuation_model_values = ()
        self._valuation_config_values = ()
        self._bidding_model_values = ()

        self._build_ui()
        self._connect_signals()
        self._reset_form()
        self._show_detail_placeholder()
        self._update_navigation()
        # 构造后立即做一次全量刷新；任何读取/渲染异常都在页内显示为错误态，不向调用方抛出。
        self.refresh()

    # ------------------------------------------------------------------ 公开方法

    def refresh(self) -> None:
        """刷新当前已生效筛选的结果（保持当前页，页越界时回退到末页）。

        不重新读取表单里的未提交改动；主窗口切到本页或运行结束后调用即可看到新保存
        的对局。读取/渲染异常在页内显示为错误态，不抛出。
        """
        self._clear_error()
        self._load_active_page(clamp=True)

    # ------------------------------------------------------------------ 构建 UI

    def _make_date_edit(self, name: str, tooltip: str) -> QDateEdit:
        edit: QDateEdit = QDateEdit()
        edit.setObjectName(name)
        edit.setCalendarPopup(True)
        edit.setDisplayFormat(DATE_EDIT_FORMAT)
        minimum: QDate = QDate(UNSET_DATE.year, UNSET_DATE.month, UNSET_DATE.day)
        edit.setMinimumDate(minimum)
        edit.setSpecialValueText(UNSET_DATE_TEXT)
        edit.setDate(minimum)
        edit.setToolTip(tooltip)
        edit.setFixedWidth(114)
        return edit

    def _make_int_edit(self, name: str, placeholder: str, tooltip: str) -> QLineEdit:
        edit: QLineEdit = QLineEdit()
        edit.setObjectName(name)
        edit.setPlaceholderText(placeholder)
        edit.setAlignment(Qt.AlignmentFlag.AlignRight)
        edit.setFixedWidth(104)
        edit.setToolTip(tooltip)
        return edit

    def _make_readonly_table(self, name: str, headers: tuple[str, ...]) -> QTableWidget:
        table: QTableWidget = QTableWidget(0, len(headers))
        table.setObjectName(name)
        table.setHorizontalHeaderLabels(list(headers))
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setAlternatingRowColors(True)
        table.setWordWrap(False)
        table.verticalHeader().setVisible(False)
        return table

    def _build_ui(self) -> None:
        self.setObjectName("history_page")
        root: QVBoxLayout = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(6)

        # ---- 筛选表单
        filter_group: QGroupBox = QGroupBox(
            "筛选条件（日期为本地自然日闭区间；金额/收益为闭区间，留空表示不限）"
        )
        filter_group.setObjectName("history_filter")
        self._filter_group = filter_group
        filter_layout: QVBoxLayout = QVBoxLayout(filter_group)
        filter_layout.setContentsMargins(10, 8, 10, 8)
        filter_layout.setSpacing(4)

        self._finished_from_date = self._make_date_edit(
            "finished_from_date", "完成日期起（本地自然日，含当天）；“不限”表示不设下界"
        )
        self._finished_to_date = self._make_date_edit(
            "finished_to_date", "完成日期止（本地自然日，含当天）；“不限”表示不设上界"
        )
        self._started_from_date = self._make_date_edit(
            "started_from_date", "开始日期起（本地自然日，含当天）；“不限”表示不设下界"
        )
        self._started_to_date = self._make_date_edit(
            "started_to_date", "开始日期止（本地自然日，含当天）；“不限”表示不设上界"
        )

        self._venue_combo = QComboBox()
        self._venue_combo.setObjectName("venue_combo")
        self._venue_combo.setToolTip("按运行配置里选择的场地筛选")
        self._assistant_combo = QComboBox()
        self._assistant_combo.setObjectName("assistant_combo")
        self._assistant_combo.setToolTip("按运行配置里选择的角色筛选")
        self._box_combo = QComboBox()
        self._box_combo.setObjectName("box_combo")
        self._box_combo.setToolTip("按整局各回合快照首个非空的箱子值筛选")
        self._buff_combo = QComboBox()
        self._buff_combo.setObjectName("buff_combo")
        self._buff_combo.setToolTip("按整局各回合快照首个非空的场地 buff 筛选")
        self._outcome_combo = QComboBox()
        self._outcome_combo.setObjectName("outcome_combo")
        self._outcome_combo.setToolTip("结果：我方获胜 / 他人获胜 / 流拍 / 退出（互斥）")

        self._venue_combo.addItem("不限", None)
        venue_values: list[Venue | None] = [None]
        for venue in Venue:
            self._venue_combo.addItem(venue.value, venue)
            venue_values.append(venue)
        self._venue_values = tuple(venue_values)

        self._assistant_combo.addItem("不限", None)
        assistant_values: list[AssistantRole | None] = [None]
        for assistant in AssistantRole:
            self._assistant_combo.addItem(assistant.value, assistant)
            assistant_values.append(assistant)
        self._assistant_values = tuple(assistant_values)

        self._box_combo.addItem("不限", None)
        box_values: list[BoxType | None] = [None]
        for box in BoxType:
            self._box_combo.addItem(box.value, box)
            box_values.append(box)
        self._box_values = tuple(box_values)

        self._buff_combo.addItem("不限", None)
        buff_values: list[FieldBuff | None] = [None]
        for buff in FieldBuff:
            self._buff_combo.addItem(buff.value, buff)
            buff_values.append(buff)
        self._buff_values = tuple(buff_values)

        self._outcome_values = (
            None,
            HistoryOutcome.SELF_WON,
            HistoryOutcome.OTHER_WON,
            HistoryOutcome.NO_SALE,
            HistoryOutcome.EXITED,
        )
        self._outcome_combo.addItem("不限", None)
        for outcome in self._outcome_values[1:]:
            self._outcome_combo.addItem(outcome_label(outcome), outcome)

        self._valuation_model_combo = QComboBox()
        self._valuation_model_combo.setObjectName("valuation_model_combo")
        self._valuation_model_combo.setToolTip("按估价模型 ID 筛选（选项来自模型目录）")
        self._valuation_config_combo = QComboBox()
        self._valuation_config_combo.setObjectName("valuation_config_combo")
        self._valuation_config_combo.setToolTip("按估价配置名筛选（选项来自模型目录）")
        self._bidding_model_combo = QComboBox()
        self._bidding_model_combo.setObjectName("bidding_model_combo")
        self._bidding_model_combo.setToolTip("按出价模型 ID 筛选（选项来自模型目录）")

        self._valuation_model_combo.addItem("不限", None)
        valuation_model_values: list[str | None] = [None]
        for option in self._options.valuation_models:
            self._valuation_model_combo.addItem(option.label, option.value)
            valuation_model_values.append(option.value)
        self._valuation_model_values = tuple(valuation_model_values)

        self._valuation_config_combo.addItem("不限", None)
        valuation_config_values: list[str | None] = [None]
        for option in self._options.valuation_configs:
            self._valuation_config_combo.addItem(option.label, option.value)
            valuation_config_values.append(option.value)
        self._valuation_config_values = tuple(valuation_config_values)

        self._bidding_model_combo.addItem("不限", None)
        bidding_model_values: list[str | None] = [None]
        for option in self._options.bidding_models:
            self._bidding_model_combo.addItem(option.label, option.value)
            bidding_model_values.append(option.value)
        self._bidding_model_values = tuple(bidding_model_values)

        amount_tip: str = "只能是整数；留空=不限；闭区间端点；不自动截断或改写（支持负号）"
        self._deal_price_min_edit = self._make_int_edit(
            "deal_price_min_edit", "最低", "成交价下限（不能为负）；" + amount_tip
        )
        self._deal_price_max_edit = self._make_int_edit(
            "deal_price_max_edit", "最高", "成交价上限（不能为负）；" + amount_tip
        )
        self._actual_value_min_edit = self._make_int_edit(
            "actual_value_min_edit", "最低", "实际价值下限（不能为负）；" + amount_tip
        )
        self._actual_value_max_edit = self._make_int_edit(
            "actual_value_max_edit", "最高", "实际价值上限（不能为负）；" + amount_tip
        )
        self._profit_loss_min_edit = self._make_int_edit(
            "profit_loss_min_edit",
            "最低",
            "收益下限（可为负，负数表示亏损）；" + amount_tip,
        )
        self._profit_loss_max_edit = self._make_int_edit(
            "profit_loss_max_edit",
            "最高",
            "收益上限（可为负，负数表示亏损）；" + amount_tip,
        )

        row1: QHBoxLayout = QHBoxLayout()
        row1.setSpacing(6)
        row1.addWidget(QLabel("完成日期"))
        row1.addWidget(self._finished_from_date)
        row1.addWidget(QLabel("至"))
        row1.addWidget(self._finished_to_date)
        row1.addSpacing(12)
        row1.addWidget(QLabel("开始日期"))
        row1.addWidget(self._started_from_date)
        row1.addWidget(QLabel("至"))
        row1.addWidget(self._started_to_date)
        row1.addStretch(1)
        filter_layout.addLayout(row1)

        row2: QHBoxLayout = QHBoxLayout()
        row2.setSpacing(6)
        row2.addWidget(QLabel("场地"))
        row2.addWidget(self._venue_combo)
        row2.addWidget(QLabel("角色"))
        row2.addWidget(self._assistant_combo)
        row2.addWidget(QLabel("箱子"))
        row2.addWidget(self._box_combo)
        row2.addWidget(QLabel("场地 buff"))
        row2.addWidget(self._buff_combo)
        row2.addWidget(QLabel("结果"))
        row2.addWidget(self._outcome_combo)
        row2.addStretch(1)
        filter_layout.addLayout(row2)

        row3: QHBoxLayout = QHBoxLayout()
        row3.setSpacing(6)
        row3.addWidget(QLabel("估价模型"))
        row3.addWidget(self._valuation_model_combo)
        row3.addWidget(QLabel("估价配置"))
        row3.addWidget(self._valuation_config_combo)
        row3.addWidget(QLabel("出价模型"))
        row3.addWidget(self._bidding_model_combo)
        row3.addStretch(1)
        filter_layout.addLayout(row3)

        row4: QHBoxLayout = QHBoxLayout()
        row4.setSpacing(6)
        row4.addWidget(QLabel("成交价"))
        row4.addWidget(self._deal_price_min_edit)
        row4.addWidget(QLabel("至"))
        row4.addWidget(self._deal_price_max_edit)
        row4.addSpacing(10)
        row4.addWidget(QLabel("实际价值"))
        row4.addWidget(self._actual_value_min_edit)
        row4.addWidget(QLabel("至"))
        row4.addWidget(self._actual_value_max_edit)
        row4.addSpacing(10)
        row4.addWidget(QLabel("收益"))
        row4.addWidget(self._profit_loss_min_edit)
        row4.addWidget(QLabel("至"))
        row4.addWidget(self._profit_loss_max_edit)
        row4.addStretch(1)
        filter_layout.addLayout(row4)

        self._query_button = QPushButton("查询")
        self._query_button.setObjectName("query_button")
        self._query_button.setToolTip("按当前表单筛选并从第 1 页查询（金额输入框内回车也可触发）")
        self._reset_button = QPushButton("重置")
        self._reset_button.setObjectName("reset_button")
        self._reset_button.setToolTip("清空全部筛选条件，并从第 1 页查询全部对局")
        self._refresh_button = QPushButton("刷新")
        self._refresh_button.setObjectName("refresh_button")
        self._refresh_button.setToolTip("沿用已生效的筛选重新读取当前页（不套用未提交的表单改动）")
        row5: QHBoxLayout = QHBoxLayout()
        row5.setSpacing(6)
        row5.addStretch(1)
        row5.addWidget(self._query_button)
        row5.addWidget(self._reset_button)
        row5.addWidget(self._refresh_button)
        filter_layout.addLayout(row5)

        root.addWidget(filter_group)

        self._error_label = QLabel("")
        self._error_label.setObjectName("error_label")
        self._error_label.setTextFormat(Qt.TextFormat.PlainText)
        self._error_label.setWordWrap(True)
        self._error_label.setStyleSheet(f"color: {_ERROR_COLOR}; font-weight: 600;")
        self._error_label.setVisible(False)
        root.addWidget(self._error_label)

        # ---- 摘要 + 分页栏
        nav_row: QHBoxLayout = QHBoxLayout()
        nav_row.setSpacing(6)
        self._summary_label = QLabel("")
        self._summary_label.setObjectName("summary_label")
        self._summary_label.setTextFormat(Qt.TextFormat.PlainText)
        nav_row.addWidget(self._summary_label, 1)
        nav_row.addWidget(QLabel("每页"))
        self._page_size_combo = QComboBox()
        self._page_size_combo.setObjectName("page_size_combo")
        self._page_size_combo.setToolTip("每页条数；切换后沿用已生效筛选并从第 1 页重新读取")
        for size in PAGE_SIZE_OPTIONS:
            self._page_size_combo.addItem(f"{size} 条/页", size)
        nav_row.addWidget(self._page_size_combo)
        self._previous_button = QPushButton("上一页")
        self._previous_button.setObjectName("previous_button")
        self._previous_button.setEnabled(False)
        nav_row.addWidget(self._previous_button)
        self._next_button = QPushButton("下一页")
        self._next_button.setObjectName("next_button")
        self._next_button.setEnabled(False)
        nav_row.addWidget(self._next_button)
        root.addLayout(nav_row)

        # ---- 列表
        self._table = self._make_readonly_table("table", GAME_TABLE_HEADERS)
        self._table.setToolTip("按完成时间倒序；点击某一行查看该局完整结构化详情")
        self._table.setMinimumHeight(140)
        game_header: QHeaderView = self._table.horizontalHeader()
        game_header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        game_header.setSectionResizeMode(_VALUATION_COLUMN, QHeaderView.ResizeMode.Stretch)
        game_header.setSectionResizeMode(_BIDDING_COLUMN, QHeaderView.ResizeMode.Stretch)
        game_header.setStretchLastSection(False)
        game_header.setHighlightSections(False)

        # ---- 详情 + 藏品统计
        self._detail_browser = QTextBrowser()
        self._detail_browser.setObjectName("detail_browser")
        self._detail_browser.setOpenLinks(False)
        self._detail_browser.setOpenExternalLinks(False)
        self._detail_browser.setReadOnly(True)
        self._detail_browser.setMinimumHeight(160)
        self._detail_browser.setToolTip("对局完整结构化详情（只读；内容较长可滚动）")

        occurrences_group: QGroupBox = QGroupBox(
            "真值藏品统计（当前筛选的全部匹配对局；退出局无真值、不统计）"
        )
        occurrences_group.setObjectName("occurrences_group")
        occurrences_layout: QVBoxLayout = QVBoxLayout(occurrences_group)
        occurrences_layout.setContentsMargins(8, 8, 8, 8)
        occurrences_layout.setSpacing(4)
        self._occurrences_label = QLabel("")
        self._occurrences_label.setObjectName("occurrences_label")
        self._occurrences_label.setTextFormat(Qt.TextFormat.PlainText)
        self._occurrences_label.setWordWrap(True)
        occurrences_layout.addWidget(self._occurrences_label)
        self._occurrences_table = self._make_readonly_table(
            "occurrences_table", OCCURRENCE_TABLE_HEADERS
        )
        self._occurrences_table.setToolTip(
            "来自结算最终真值网格（game_items）；出现次数按件计，涉及局数为不同对局数"
        )
        occ_header: QHeaderView = self._occurrences_table.horizontalHeader()
        occ_header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        occ_header.setSectionResizeMode(_OCCURRENCE_NAME_COLUMN, QHeaderView.ResizeMode.Stretch)
        occ_header.setStretchLastSection(False)
        occ_header.setHighlightSections(False)
        occurrences_layout.addWidget(self._occurrences_table, 1)

        bottom_splitter: QSplitter = QSplitter(Qt.Orientation.Horizontal)
        bottom_splitter.setObjectName("history_bottom_splitter")
        bottom_splitter.setChildrenCollapsible(False)
        bottom_splitter.addWidget(self._detail_browser)
        bottom_splitter.addWidget(occurrences_group)
        bottom_splitter.setStretchFactor(0, 3)
        bottom_splitter.setStretchFactor(1, 2)
        bottom_splitter.setSizes([600, 380])

        main_splitter: QSplitter = QSplitter(Qt.Orientation.Vertical)
        main_splitter.setObjectName("history_splitter")
        main_splitter.setChildrenCollapsible(False)
        main_splitter.addWidget(self._table)
        main_splitter.addWidget(bottom_splitter)
        main_splitter.setStretchFactor(0, 2)
        main_splitter.setStretchFactor(1, 3)
        main_splitter.setSizes([240, 380])
        root.addWidget(main_splitter, 1)

        self._field_widgets = {
            "finished_from": self._finished_from_date,
            "finished_to": self._finished_to_date,
            "started_from": self._started_from_date,
            "started_to": self._started_to_date,
            "deal_price": self._deal_price_min_edit,
            "deal_price_min": self._deal_price_min_edit,
            "deal_price_max": self._deal_price_max_edit,
            "actual_value": self._actual_value_min_edit,
            "actual_value_min": self._actual_value_min_edit,
            "actual_value_max": self._actual_value_max_edit,
            "profit_loss": self._profit_loss_min_edit,
            "profit_loss_min": self._profit_loss_min_edit,
            "profit_loss_max": self._profit_loss_max_edit,
        }

    def _connect_signals(self) -> None:
        self._query_button.clicked.connect(self._on_query_clicked)
        self._reset_button.clicked.connect(self._on_reset_clicked)
        self._refresh_button.clicked.connect(self.refresh)
        self._previous_button.clicked.connect(self._on_previous_clicked)
        self._next_button.clicked.connect(self._on_next_clicked)
        self._page_size_combo.currentIndexChanged.connect(self._on_page_size_changed)
        self._table.itemSelectionChanged.connect(self._on_selection_changed)
        for edit in self._int_edits():
            edit.returnPressed.connect(self._on_query_clicked)

    def _date_edits(self) -> tuple[QDateEdit, ...]:
        return (
            self._finished_from_date,
            self._finished_to_date,
            self._started_from_date,
            self._started_to_date,
        )

    def _int_edits(self) -> tuple[QLineEdit, ...]:
        return (
            self._deal_price_min_edit,
            self._deal_price_max_edit,
            self._actual_value_min_edit,
            self._actual_value_max_edit,
            self._profit_loss_min_edit,
            self._profit_loss_max_edit,
        )

    # ------------------------------------------------------------------ 表单读写

    def _reset_form(self) -> None:
        for combo in (
            self._venue_combo,
            self._assistant_combo,
            self._box_combo,
            self._buff_combo,
            self._outcome_combo,
            self._valuation_model_combo,
            self._valuation_config_combo,
            self._bidding_model_combo,
        ):
            combo.setCurrentIndex(0)
        for edit in self._int_edits():
            edit.clear()
        for date_edit in self._date_edits():
            date_edit.setDate(date_edit.minimumDate())

    def _read_date(self, edit: QDateEdit) -> date | None:
        if edit.date() == edit.minimumDate():
            return None
        value: date = edit.date().toPython()
        if not isinstance(value, date) or isinstance(value, datetime):
            raise HistoryFilterError("date", "日期", "日期控件值非法")
        return value

    def _read_combo_value(self, combo: QComboBox, values: tuple[str | None, ...]) -> str | None:
        index: int = combo.currentIndex()
        if 0 <= index < len(values):
            return values[index]
        return None

    def _read_draft(self) -> HistoryFilterDraft:
        """读取表单为草稿；数值文本非法时抛 ``HistoryFilterError``（不回写/不截断输入）。"""
        finished_from: date | None = self._read_date(self._finished_from_date)
        finished_to: date | None = self._read_date(self._finished_to_date)
        started_from: date | None = self._read_date(self._started_from_date)
        started_to: date | None = self._read_date(self._started_to_date)

        venue_index: int = self._venue_combo.currentIndex()
        venue: Venue | None = (
            self._venue_values[venue_index]
            if 0 <= venue_index < len(self._venue_values)
            else None
        )
        assistant_index: int = self._assistant_combo.currentIndex()
        assistant: AssistantRole | None = (
            self._assistant_values[assistant_index]
            if 0 <= assistant_index < len(self._assistant_values)
            else None
        )
        box_index: int = self._box_combo.currentIndex()
        box: BoxType | None = (
            self._box_values[box_index] if 0 <= box_index < len(self._box_values) else None
        )
        buff_index: int = self._buff_combo.currentIndex()
        buff: FieldBuff | None = (
            self._buff_values[buff_index]
            if 0 <= buff_index < len(self._buff_values)
            else None
        )
        outcome_index: int = self._outcome_combo.currentIndex()
        outcome: HistoryOutcome | None = (
            self._outcome_values[outcome_index]
            if 0 <= outcome_index < len(self._outcome_values)
            else None
        )

        valuation_model_id: str | None = self._read_combo_value(
            self._valuation_model_combo, self._valuation_model_values
        )
        valuation_config: str | None = self._read_combo_value(
            self._valuation_config_combo, self._valuation_config_values
        )
        bidding_model_id: str | None = self._read_combo_value(
            self._bidding_model_combo, self._bidding_model_values
        )

        deal_price_min: IntDraft = parse_optional_int(
            self._deal_price_min_edit.text(),
            field="deal_price_min",
            label="成交价最小值",
            allow_negative=False,
        )
        deal_price_max: IntDraft = parse_optional_int(
            self._deal_price_max_edit.text(),
            field="deal_price_max",
            label="成交价最大值",
            allow_negative=False,
        )
        actual_value_min: IntDraft = parse_optional_int(
            self._actual_value_min_edit.text(),
            field="actual_value_min",
            label="实际价值最小值",
            allow_negative=False,
        )
        actual_value_max: IntDraft = parse_optional_int(
            self._actual_value_max_edit.text(),
            field="actual_value_max",
            label="实际价值最大值",
            allow_negative=False,
        )
        profit_loss_min: IntDraft = parse_optional_int(
            self._profit_loss_min_edit.text(),
            field="profit_loss_min",
            label="收益最小值",
            allow_negative=True,
        )
        profit_loss_max: IntDraft = parse_optional_int(
            self._profit_loss_max_edit.text(),
            field="profit_loss_max",
            label="收益最大值",
            allow_negative=True,
        )

        return HistoryFilterDraft(
            finished_from=finished_from,
            finished_to=finished_to,
            started_from=started_from,
            started_to=started_to,
            venue=venue,
            assistant=assistant,
            box=box,
            buff=buff,
            valuation_model_id=valuation_model_id,
            valuation_config=valuation_config,
            bidding_model_id=bidding_model_id,
            outcome=outcome,
            deal_price_min=deal_price_min,
            deal_price_max=deal_price_max,
            actual_value_min=actual_value_min,
            actual_value_max=actual_value_max,
            profit_loss_min=profit_loss_min,
            profit_loss_max=profit_loss_max,
        )

    # ------------------------------------------------------------------ 错误与焦点

    def _clear_error(self) -> None:
        self._error_label.setText("")
        self._error_label.setVisible(False)

    def _set_error(self, message: str) -> None:
        self._error_label.setText(message)
        self._error_label.setVisible(True)

    def _focus_field(self, field: str) -> None:
        widget: QWidget | None = self._field_widgets.get(field)
        if widget is not None:
            widget.setFocus()

    def _show_filter_error(self, error: HistoryFilterError) -> None:
        self._set_error(f"{FILTER_ERROR_PREFIX}{error}")
        self._focus_field(error.field)

    # ------------------------------------------------------------------ 按钮/分页事件

    def _on_query_clicked(self) -> None:
        self._clear_error()
        try:
            draft: HistoryFilterDraft = self._read_draft()
            query: GameFilter = self._service.build_game_filter(draft)
        except HistoryFilterError as exc:
            self._show_filter_error(exc)
            return
        self._active_filter = query
        self._page_index = 0
        self._load_active_page(clamp=True)

    def _on_reset_clicked(self) -> None:
        self._reset_form()
        self._active_filter = GameFilter()
        self._page_index = 0
        self._clear_error()
        self._load_active_page(clamp=True)

    def _on_previous_clicked(self) -> None:
        if self._page_index <= 0 or self._total <= 0:
            return
        self._page_index -= 1
        self._clear_error()
        self._load_active_page(clamp=True)

    def _on_next_clicked(self) -> None:
        if self._total <= 0 or self._page_index + 1 >= self._page_count:
            return
        self._page_index += 1
        self._clear_error()
        self._load_active_page(clamp=True)

    def _on_page_size_changed(self, index: int) -> None:
        if not 0 <= index < len(PAGE_SIZE_OPTIONS):
            return
        new_size: int = PAGE_SIZE_OPTIONS[index]
        if new_size == self._page_size:
            return
        self._page_size = new_size
        self._page_index = 0
        self._clear_error()
        self._load_active_page(clamp=True)

    # ------------------------------------------------------------------ 读取与展示

    def _load_active_page(self, *, clamp: bool) -> None:
        """用已生效筛选读取当前页，再独立读取藏品统计；异常分流到各自错误态。"""
        query: GameFilter = self._active_filter
        try:
            page: GamePage = self._service.list_page(
                query, page_index=self._page_index, page_size=self._page_size
            )
            if clamp and page.total > 0 and not page.items and self._page_index > 0:
                last_index: int = (page.total - 1) // self._page_size
                if last_index < self._page_index:
                    self._page_index = last_index
                    page = self._service.list_page(
                        query, page_index=self._page_index, page_size=self._page_size
                    )
            if page.total == 0:
                self._page_index = 0
            self._apply_page(page)
        except Exception as exc:  # UI 边界：存储/坏数据异常必须显示为错误态，不能崩溃
            self._show_query_error(exc)
            return
        try:
            occurrences: tuple[ItemOccurrence, ...] = self._service.item_occurrences(query)
            self._apply_occurrences(occurrences)
        except Exception as exc:  # 藏品统计错误单独显示，不清空已显示的列表
            self._show_occurrences_error(exc)

    def _show_detail_placeholder(self) -> None:
        self._detail_browser.setHtml(render_notice("对局详情", DETAIL_PLACEHOLDER_TEXT))

    def _show_query_error(self, exc: Exception) -> None:
        self._total = 0
        self._page_count = 0
        self._set_error(f"{QUERY_ERROR_PREFIX}{_describe_error(exc)}")
        self._summary_label.setText(SUMMARY_ERROR_TEXT)
        self._summary_label.setToolTip("")
        self._populating = True
        try:
            self._table.clearSelection()
            self._table.setRowCount(0)
        finally:
            self._populating = False
        self._occurrences_table.setRowCount(0)
        self._occurrences_label.setStyleSheet(f"color: {_MUTED_COLOR};")
        self._occurrences_label.setText(OCCURRENCES_UNAVAILABLE_TEXT)
        self._detail_browser.setHtml(
            render_notice("查询历史失败", "未能读取历史数据；请查看上方错误信息后重试。")
        )
        self._update_navigation()

    def _show_occurrences_error(self, exc: Exception) -> None:
        self._occurrences_table.setRowCount(0)
        self._occurrences_label.setStyleSheet(
            f"color: {_ERROR_COLOR}; font-weight: 600;"
        )
        self._occurrences_label.setText(
            f"{OCCURRENCES_ERROR_PREFIX}{_describe_error(exc)}"
        )

    def _update_navigation(self) -> None:
        has_previous: bool = self._total > 0 and self._page_index > 0
        has_next: bool = self._total > 0 and self._page_index + 1 < self._page_count
        self._previous_button.setEnabled(has_previous)
        self._next_button.setEnabled(has_next)

    def _apply_page(self, page: GamePage) -> None:
        self._total = page.total
        self._page_count = (
            0
            if page.total == 0
            else (page.total + self._page_size - 1) // self._page_size
        )
        if self._total > 0 and self._page_index >= self._page_count:
            self._page_index = self._page_count - 1
        self._populating = True
        try:
            self._table.clearSelection()
            self._table.setRowCount(0)
            self._table.setRowCount(len(page.items))
            for row_index, summary in enumerate(page.items):
                valuation_label: str = _option_label(
                    self._options.valuation_models, summary.valuation_model_id
                )
                config_label: str = _option_label(
                    self._options.valuation_configs, summary.valuation_config
                )
                bidding_label: str = _option_label(
                    self._options.bidding_models, summary.bidding_model_id
                )
                cells: tuple[str, ...] = game_table_cells(
                    summary,
                    local_tz=self._service.local_tz,
                    valuation_model_label=short_option_label(valuation_label),
                    valuation_config_label=short_option_label(config_label),
                    bidding_model_label=short_option_label(bidding_label),
                )
                for column, text in enumerate(cells):
                    item: QTableWidgetItem = QTableWidgetItem(text)
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    if column in _RIGHT_ALIGNED_COLUMNS:
                        item.setTextAlignment(
                            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                        )
                    elif column == _RESULT_COLUMN:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self._table.setItem(row_index, column, item)
                first_item: QTableWidgetItem | None = self._table.item(row_index, 0)
                if first_item is not None:
                    first_item.setData(Qt.ItemDataRole.UserRole, summary.game_id)
                    first_item.setToolTip(
                        f"game_id：{summary.game_id}\nrun_id：{summary.run_id}\n"
                        f"局序号：{summary.game_index}\n点击本行查看完整详情"
                    )
        finally:
            self._populating = False

        if page.total == 0:
            self._summary_label.setText(EMPTY_RESULT_TEXT)
            self._summary_label.setToolTip("当前筛选下没有对局；请调整条件或点“重置”。")
            self._detail_browser.setHtml(
                render_notice("对局详情", DETAIL_EMPTY_RESULT_TEXT)
            )
        else:
            self._summary_label.setText(
                f"共 {page.total} 局 · 第 {self._page_index + 1} / {self._page_count} 页"
                f" · 每页 {self._page_size} 条"
            )
            self._summary_label.setToolTip("按完成时间倒序；时间均为本地时间。")
            self._show_detail_placeholder()
        self._update_navigation()

    def _apply_occurrences(self, occurrences: tuple[ItemOccurrence, ...]) -> None:
        self._occurrences_table.setRowCount(0)
        self._occurrences_label.setStyleSheet(f"color: {_MUTED_COLOR};")
        if not occurrences:
            self._occurrences_label.setText(NO_OCCURRENCES_TEXT)
            return
        total_occurrences: int = 0
        for occurrence in occurrences:
            total_occurrences += occurrence.occurrence_count
        self._occurrences_label.setText(
            f"共 {len(occurrences)} 种真值藏品 · 累计出现 {total_occurrences} 次"
            "（当前筛选的全部匹配对局，非仅当前页）"
        )
        self._occurrences_table.setRowCount(len(occurrences))
        for row_index, occurrence in enumerate(occurrences):
            item_name: str = self._service.item_name(occurrence.item_id)
            cells: tuple[str, ...] = occurrence_table_cells(
                occurrence, item_name=item_name
            )
            for column, text in enumerate(cells):
                cell: QTableWidgetItem = QTableWidgetItem(text)
                cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if column >= 2:
                    cell.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                if column == _OCCURRENCE_NAME_COLUMN:
                    cell.setToolTip(f"item_id={occurrence.item_id}：{item_name}")
                self._occurrences_table.setItem(row_index, column, cell)

    # ------------------------------------------------------------------ 选择与详情

    def _selected_game_id(self) -> str | None:
        model: QItemSelectionModel | None = self._table.selectionModel()
        if model is None:
            return None
        indexes: list[QModelIndex] = model.selectedRows()
        if not indexes:
            return None
        row: int = indexes[0].row()
        item: QTableWidgetItem | None = self._table.item(row, 0)
        if item is None:
            return None
        raw: str | None = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(raw, str) and raw:
            return raw
        return None

    def _on_selection_changed(self) -> None:
        if self._populating:
            return
        game_id: str | None = self._selected_game_id()
        if game_id is None:
            self._show_detail_placeholder()
            return
        self._show_detail(game_id)

    def _show_detail(self, game_id: str) -> None:
        self._clear_error()
        record: GameRecord | None
        try:
            record = self._service.get_game(game_id)
        except Exception as exc:  # UI 边界：读取/坏数据异常显示错误，不清空列表
            self._set_error(f"{DETAIL_ERROR_PREFIX}{_describe_error(exc)}")
            self._detail_browser.setHtml(
                render_notice(
                    "读取对局详情失败",
                    "无法读取该对局的结构化详情；请稍后重试或刷新列表。",
                )
            )
            return
        if record is None:
            self._detail_browser.setHtml(
                render_notice(
                    "未找到对局",
                    f"未找到对局 {game_id}：该记录可能已被清理或不存在。",
                )
            )
            return
        try:
            html_text: str = render_game_detail(
                record,
                self._service.catalog,
                local_tz=self._service.local_tz,
            )
        except Exception as exc:  # 渲染失败同样转成可见错误，不让 UI 崩溃
            self._set_error(f"{DETAIL_RENDER_ERROR_PREFIX}{_describe_error(exc)}")
            self._detail_browser.setHtml(
                render_notice(
                    "对局详情无法显示",
                    "该对局的结构化记录无法渲染；请查看上方错误信息。",
                )
            )
            return
        self._detail_browser.setHtml(html_text)
        self._detail_browser.verticalScrollBar().setValue(0)
