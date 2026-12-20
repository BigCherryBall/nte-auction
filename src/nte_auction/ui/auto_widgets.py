"""“自动拍卖”页的自定义 PySide6 控件与页面级错误类型。

本模块只做界面状态与草稿映射，不创建线程、不调用模型/存储/游戏，也不调用
``build_run_config``。页面通过信号把开始/停止请求交给 MainWindow；数值的合法性
（尤其是高级参数的概率和、三档比例非递减等跨字段约束）仍由
``app.config_builder.build_run_config`` 统一判定。页面自身只对“未选角色”
“策略内部不一致”等页面级错误抛 ``AutoFormError``。

控件约定：
- 每个可交互控件都有稳定的 ``objectName``，供测试与 MainWindow 集成定位；
- 不依赖控件遍历顺序表达道具顺序：``OrderedInstrumentList`` 自己维护有序列表；
- 条件行默认未启用；只有启用行才会生成 ``ConditionRule``。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from PySide6.QtCore import QSize, Qt, Signal, SignalInstance
from PySide6.QtGui import QFont, QResizeEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from nte_auction.domain.config import ConditionRule, InstrumentPolicy, no_instrument
from nte_auction.domain.enums import (
    BoxType,
    ConditionCombinator,
    ConditionKind,
    InstrumentGroup,
    InstrumentId,
    InstrumentPolicyMode,
)
from nte_auction.models.catalog import Quality
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.geometry import ALL_GRID_SHAPES, GridShape

# 条件行阈值范围（与评审口径一致）。
_ESTIMATE_THRESHOLD_MAX: int = 50_000_000
_CELLS_THRESHOLD_MAX: int = 250

# 条件类型下拉顺序 = 评审稿的六种条件顺序 = ConditionKind 定义顺序。
CONDITION_KIND_OPTIONS: tuple[tuple[ConditionKind, str], ...] = (
    (ConditionKind.SHAPE_EXISTS, "存在轮廓"),
    (ConditionKind.QUALITY_EXISTS, "存在品质"),
    (ConditionKind.BOX_IS, "箱子类型"),
    (ConditionKind.BUFF_IS, "场地 buff"),
    (ConditionKind.SYSTEM_ESTIMATE_ABOVE, "系统估价大于"),
    (ConditionKind.TOTAL_CELLS_ABOVE, "总格数大于"),
)

# 品质六项（不含 UNKNOWN），顺序与 Quality 定义一致。
QUALITY_OPTIONS: tuple[Quality, ...] = tuple(
    quality for quality in Quality if quality is not Quality.UNKNOWN
)

# “不限制”= None 在前，随后是完整枚举。
BOX_OPTIONS: tuple[BoxType | None, ...] = (None,) + tuple(BoxType)
BUFF_OPTIONS: tuple[FieldBuff | None, ...] = (None,) + tuple(FieldBuff)

# 每回合使用方式（顺序即 combo 索引）。
_MODE_OPTIONS: tuple[tuple[str, InstrumentPolicyMode], ...] = (
    ("不使用道具", InstrumentPolicyMode.NONE),
    ("直接按顺序使用", InstrumentPolicyMode.DIRECT),
    ("条件使用", InstrumentPolicyMode.CONDITIONAL),
)

# 条件组合方式（顺序即 combo 索引）。
_COMBINATOR_OPTIONS: tuple[tuple[str, ConditionCombinator], ...] = (
    ("同时满足（ALL）", ConditionCombinator.ALL),
    ("任一满足（ANY）", ConditionCombinator.ANY),
)

_PAGE_SHAPE: int = 0
_PAGE_QUALITY: int = 1


class AutoFormError(ValueError):
    """页面级表单错误；``str(exc)`` 是可直接展示的中文整体消息。

    MainWindow 捕获 ``ValueError`` 后调用 ``page.set_form_error(str(exc))``。
    数值范围/跨字段约束不在这里重复实现，仍由 ``build_run_config`` 负责。
    """


def make_hint_label(
    text: str,
    object_name: str,
    parent: QWidget | None = None,
) -> QLabel:
    """创建可见的内联帮助/说明标签（自动换行、可选中文本、主题 role=hint）。"""
    label: QLabel = WrappingLabel(text, parent)
    label.setObjectName(object_name)
    label.setProperty("role", "hint")
    return label


class WrappingLabel(QLabel):
    """随实际宽度自动调整高度的换行标签。

    直接启用 QLabel 的 heightForWidth 时，QScrollArea + 多层布局会按最小宽度下的
    缓存高度留出大片空白；这里改为在每次宽度变化时把固定高度同步为当前宽度下的
    换行高度，布局随后按普通固定高度项重新计算，滚动范围和窗口缩放都稳定。
    """

    _syncing: bool

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._syncing = False
        self.setWordWrap(True)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._sync_height()

    def setText(self, text: str) -> None:
        super().setText(text)
        self._sync_height()

    def _sync_height(self) -> None:
        if self._syncing:
            return
        width: int = self.width()
        if width <= 0:
            return
        self._syncing = True
        try:
            # 已设固定高度时 QLabel.heightForWidth 会直接返回该固定高度；先解除
            # 固定高度再按当前宽度重新计算换行高度，随后重新固定。
            self.setMinimumHeight(0)
            self.setMaximumHeight(16_777_215)
            height: int = self.heightForWidth(width)
            if height > 0:
                self.setFixedHeight(height)
        finally:
            self._syncing = False

    def sizeHint(self) -> QSize:
        hint: QSize = super().sizeHint()
        if self.height() > 0 and self.minimumHeight() == self.maximumHeight():
            return QSize(hint.width(), self.height())
        return hint


def _bold(toggle: QToolButton) -> None:
    font: QFont = toggle.font()
    font.setBold(True)
    toggle.setFont(font)


def _mode_index(mode: InstrumentPolicyMode) -> int:
    for index, (_, option) in enumerate(_MODE_OPTIONS):
        if option is mode:
            return index
    return 0


class CollapsibleSection(QWidget):
    """可折叠分组：整行标题按钮可鼠标点击，也可键盘聚焦后按空格/回车切换。"""

    key: str
    title: str
    toggle_button: QToolButton
    content: QWidget
    body: QVBoxLayout

    def __init__(
        self,
        *,
        key: str,
        title: str,
        expanded: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.key = key
        self.title = title
        self.setObjectName(f"section_{key}")
        root: QVBoxLayout = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)

        self.toggle_button = QToolButton(self)
        self.toggle_button.setObjectName(f"section_{key}_toggle")
        self.toggle_button.setCheckable(True)
        self.toggle_button.setChecked(expanded)
        self.toggle_button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self.toggle_button.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )
        self.toggle_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.toggle_button.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.toggle_button.setText(title)
        self.toggle_button.setToolTip("点击或按空格展开 / 收起本分组")
        self.toggle_button.setAccessibleName(f"{title}（展开或收起）")
        _bold(self.toggle_button)
        self.toggle_button.toggled.connect(self._on_toggled)
        root.addWidget(self.toggle_button)

        self.content = QWidget(self)
        self.content.setObjectName(f"section_{key}_content")
        self.body = QVBoxLayout(self.content)
        self.body.setContentsMargins(10, 2, 6, 10)
        self.body.setSpacing(8)
        root.addWidget(self.content)
        self.content.setVisible(expanded)

    def _on_toggled(self, checked: bool) -> None:
        self.content.setVisible(checked)
        self.toggle_button.setArrowType(
            Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow
        )

    def add_widget(self, widget: QWidget) -> None:
        self.body.addWidget(widget)

    def add_layout(self, layout: QLayout) -> None:
        self.body.addLayout(layout)

    def is_expanded(self) -> bool:
        return bool(self.toggle_button.isChecked())

    def set_expanded(self, expanded: bool) -> None:
        self.toggle_button.setChecked(expanded)


@dataclass(slots=True)
class _InstrumentRow:
    """有序道具列表中的一行控件引用。"""

    instrument: InstrumentId
    container: QWidget
    checkbox: QCheckBox
    order_label: QLabel
    up_button: QPushButton
    down_button: QPushButton


class OrderedInstrumentList(QWidget):
    """有序道具勾选列表：勾选先后即顺序，可上移/下移，组变更时移除失效项。

    顺序只保存在 ``_order`` 中，不依赖布局/控件遍历顺序；对外 API：
    - ``checked_ids()``：按当前顺序返回已勾选道具；
    - ``set_checked_ids(ids)``：按给定顺序设置勾选（无效/不属于当前组抛 ValueError）；
    - ``set_available_instruments(instruments)``：切换可用道具并返回被移除的失效项；
    - ``clear()``：清空勾选；
    - 信号 ``order_changed``：顺序或可用集合导致勾选变化后发出。

    行内 objectName（``prefix`` 例如 ``r1_primary``）：
    - 列表：``{prefix}_list``；
    - 行：``{prefix}_row_{ENUM_NAME}``；
    - 勾选框：``{prefix}_check_{ENUM_NAME}``；
    - 顺序号：``{prefix}_order_{ENUM_NAME}``（未选时为空文本，选中为 ``1.`` 等）；
    - 上移/下移：``{prefix}_up_{ENUM_NAME}`` / ``{prefix}_down_{ENUM_NAME}``。
    """

    order_changed: SignalInstance = Signal()

    _prefix: str
    _available: tuple[InstrumentId, ...]
    _order: list[InstrumentId]
    _rows: dict[InstrumentId, _InstrumentRow]
    _rows_layout: QVBoxLayout
    _empty_label: QLabel
    _updating: bool

    def __init__(
        self,
        instruments: Sequence[InstrumentId] = (),
        *,
        name_prefix: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._prefix = name_prefix
        self.setObjectName(f"{name_prefix}_list")
        self._available = ()
        self._order = []
        self._rows = {}
        self._updating = False

        root: QVBoxLayout = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(3)
        self._rows_layout = QVBoxLayout()
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(2)
        root.addLayout(self._rows_layout)
        self._empty_label = make_hint_label(
            "当前仪器组没有可选择的道具。",
            f"{name_prefix}_empty_label",
            self,
        )
        self._empty_label.setVisible(False)
        root.addWidget(self._empty_label)
        self.set_available_instruments(instruments)

    # ------------------------------------------------------------------ 查询
    def checked_ids(self) -> tuple[InstrumentId, ...]:
        return tuple(self._order)

    def available_instruments(self) -> tuple[InstrumentId, ...]:
        return self._available

    def has_selection(self) -> bool:
        return bool(self._order)

    # ------------------------------------------------------------------ 更新
    def set_available_instruments(
        self, instruments: Sequence[InstrumentId]
    ) -> tuple[InstrumentId, ...]:
        """替换可用道具集合并移除已失效的已选项；返回被移除的道具（按原顺序）。"""
        available: tuple[InstrumentId, ...] = tuple(instruments)
        removed: tuple[InstrumentId, ...] = tuple(
            instrument for instrument in self._order if instrument not in available
        )
        kept: list[InstrumentId] = [
            instrument for instrument in self._order if instrument in available
        ]
        order_changed: bool = kept != self._order
        self._available = available
        self._order = kept
        self._rebuild_rows()
        self._empty_label.setVisible(len(available) == 0)
        if removed or order_changed:
            self.order_changed.emit()
        return removed

    def set_checked_ids(self, instruments: Sequence[InstrumentId]) -> None:
        """按给定顺序设置已勾选道具；顺序即使用顺序，重复项忽略。"""
        wanted: list[InstrumentId] = []
        for instrument in instruments:
            if instrument not in self._available:
                raise ValueError(
                    f"道具“{instrument.value}”不属于当前仪器组，不能选中。"
                )
            if instrument not in wanted:
                wanted.append(instrument)
        changed: bool = tuple(wanted) != tuple(self._order)
        self._order = wanted
        self._refresh_rows()
        if changed:
            self.order_changed.emit()

    def clear(self) -> None:
        if not self._order:
            return
        self._order = []
        self._refresh_rows()
        self.order_changed.emit()

    # ------------------------------------------------------------------ 内部
    def _clear_rows(self) -> None:
        while self._rows_layout.count() > 0:
            item: QLayoutItem | None = self._rows_layout.takeAt(0)
            if item is None:
                break
            widget: QWidget | None = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._rows = {}

    def _rebuild_rows(self) -> None:
        self._clear_rows()
        for instrument in self._available:
            row: _InstrumentRow = self._build_row(instrument)
            self._rows[instrument] = row
            self._rows_layout.addWidget(row.container)
        self._refresh_rows()

    def _build_row(self, instrument: InstrumentId) -> _InstrumentRow:
        prefix: str = self._prefix
        name: str = instrument.name
        container: QWidget = QWidget(self)
        container.setObjectName(f"{prefix}_row_{name}")
        layout: QHBoxLayout = QHBoxLayout(container)
        layout.setContentsMargins(2, 0, 2, 0)
        layout.setSpacing(6)

        order_label: QLabel = QLabel("", container)
        order_label.setObjectName(f"{prefix}_order_{name}")
        order_label.setFixedWidth(24)
        order_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        layout.addWidget(order_label)

        checkbox: QCheckBox = QCheckBox(instrument.value, container)
        checkbox.setObjectName(f"{prefix}_check_{name}")
        checkbox.setAccessibleName(f"选择道具 {instrument.value}")
        checkbox.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        checkbox.toggled.connect(
            lambda checked, item=instrument: self._on_checkbox_toggled(item, checked)
        )
        layout.addWidget(checkbox, 1)

        up_button: QPushButton = QPushButton("上移", container)
        up_button.setObjectName(f"{prefix}_up_{name}")
        up_button.setAccessibleName(f"上移 {instrument.value}")
        up_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        up_button.setAutoDefault(False)
        up_button.clicked.connect(
            lambda _checked=False, item=instrument: self._move(item, -1)
        )
        layout.addWidget(up_button)

        down_button: QPushButton = QPushButton("下移", container)
        down_button.setObjectName(f"{prefix}_down_{name}")
        down_button.setAccessibleName(f"下移 {instrument.value}")
        down_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        down_button.setAutoDefault(False)
        down_button.clicked.connect(
            lambda _checked=False, item=instrument: self._move(item, 1)
        )
        layout.addWidget(down_button)

        return _InstrumentRow(
            instrument=instrument,
            container=container,
            checkbox=checkbox,
            order_label=order_label,
            up_button=up_button,
            down_button=down_button,
        )

    def _refresh_rows(self) -> None:
        self._updating = True
        try:
            order_length: int = len(self._order)
            for index, instrument in enumerate(self._order):
                row: _InstrumentRow | None = self._rows.get(instrument)
                if row is None:
                    continue
                row.order_label.setText(f"{index + 1}.")
            for instrument, row in self._rows.items():
                in_order: bool = instrument in self._order
                row.checkbox.blockSignals(True)
                row.checkbox.setChecked(in_order)
                row.checkbox.blockSignals(False)
                if not in_order:
                    row.order_label.setText("")
                position: int = self._order.index(instrument) if in_order else -1
                row.up_button.setEnabled(in_order and position > 0)
                row.down_button.setEnabled(
                    in_order and 0 <= position < order_length - 1
                )
        finally:
            self._updating = False

    def _on_checkbox_toggled(self, instrument: InstrumentId, checked: bool) -> None:
        if self._updating:
            return
        if checked:
            if instrument in self._available and instrument not in self._order:
                self._order.append(instrument)
        else:
            if instrument in self._order:
                self._order.remove(instrument)
        self._refresh_rows()
        self.order_changed.emit()

    def _move(self, instrument: InstrumentId, delta: int) -> None:
        if instrument not in self._order:
            return
        index: int = self._order.index(instrument)
        target: int = index + delta
        if not 0 <= target < len(self._order):
            return
        self._order[index], self._order[target] = (
            self._order[target],
            self._order[index],
        )
        self._refresh_rows()
        self.order_changed.emit()


class ConditionRowWidget(QWidget):
    """一行道具条件：启用勾选 + 类型 + 按类型切换的值控件。

    - 默认未启用：整行除启用勾选外全部禁用，值区隐藏，不进入 ``conditions``；
    - 启用后只有当前类型对应的值控件可见/可用；
    - 存在轮廓/存在品质：勾选“不限制”时清空并禁用具体项，收集为 ``()``；
      若要选具体项，请先取消“不限制”再勾选；全部不选同样收集为 ``()``
      （不限制）。程序性 ``setChecked(True)`` 具体项时仍会反选“不限制”以保持
      互斥（界面上“不限制”勾选时具体项被禁用，需先取消“不限制”）；
    - 箱子类型/场地 buff：第一项“不限制”映射 None；已选具体值只映射到对应字段；
    - 系统估价/总格数：0 = 不设限，正数为严格“大于”阈值；
    - 只允许当前类型的字段非空：``ConditionRule`` 其余字段保持默认空值。

    objectName（``r{round}_cond{row}`` 为前缀）：
    ``..._row``、``..._enable_check``、``..._kind_combo``、``..._value_stack``、
    ``..._shape_any_check``、``..._shape_{rows}x{cols}_check``、
    ``..._quality_any_check``、``..._quality_{quality.name.lower()}_check``、
    ``..._box_combo``、``..._buff_combo``、``..._estimate_threshold_spin``、
    ``..._cells_threshold_spin``。
    """

    enable_check: QCheckBox
    kind_combo: QComboBox
    value_stack: QStackedWidget
    shape_any_check: QCheckBox
    quality_any_check: QCheckBox
    box_combo: QComboBox
    buff_combo: QComboBox
    estimate_threshold_spin: QSpinBox
    cells_threshold_spin: QSpinBox

    _round_no: int
    _row_no: int
    _prefix: str
    _updating: bool
    _pages: tuple[QWidget, ...]
    _shape_checks: dict[GridShape, QCheckBox]
    _quality_checks: dict[Quality, QCheckBox]

    def __init__(
        self,
        round_no: int,
        row_no: int,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._round_no = round_no
        self._row_no = row_no
        self._prefix = f"r{round_no}_cond{row_no}"
        self._updating = False
        self.setObjectName(f"{self._prefix}_row")

        root: QVBoxLayout = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 6)
        root.setSpacing(4)

        header: QHBoxLayout = QHBoxLayout()
        header.setSpacing(8)
        self.enable_check = QCheckBox(f"启用条件 {row_no}", self)
        self.enable_check.setObjectName(f"{self._prefix}_enable_check")
        self.enable_check.setAccessibleName(
            f"R{round_no} 条件 {row_no}：启用（只有启用的行进入策略）"
        )
        self.enable_check.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.enable_check.toggled.connect(self._on_enable_toggled)
        header.addWidget(self.enable_check)

        kind_caption: QLabel = QLabel("类型：", self)
        header.addWidget(kind_caption)
        self.kind_combo = QComboBox(self)
        self.kind_combo.setObjectName(f"{self._prefix}_kind_combo")
        self.kind_combo.setAccessibleName(f"R{round_no} 条件 {row_no} 类型")
        for _, label in CONDITION_KIND_OPTIONS:
            self.kind_combo.addItem(label)
        self.kind_combo.setCurrentIndex(0)
        self.kind_combo.currentIndexChanged.connect(self._on_kind_changed)
        header.addWidget(self.kind_combo)
        header.addStretch(1)
        root.addLayout(header)

        self.value_stack = QStackedWidget(self)
        self.value_stack.setObjectName(f"{self._prefix}_value_stack")
        self._shape_checks = {}
        self._quality_checks = {}
        pages: list[QWidget] = [
            self._build_shape_page(),
            self._build_quality_page(),
            self._build_box_page(),
            self._build_buff_page(),
            self._build_estimate_page(),
            self._build_cells_page(),
        ]
        self._pages = tuple(pages)
        for page in self._pages:
            self.value_stack.addWidget(page)
        root.addWidget(self.value_stack)

        # 默认：未启用、类型=存在轮廓、轮廓“不限制”、品质“不限制”、
        # 箱子/场地“不限制”、阈值 0。只有启用行才会进入策略。
        self.enable_check.setChecked(False)
        self.kind_combo.setCurrentIndex(0)
        self.shape_any_check.setChecked(True)
        self.quality_any_check.setChecked(True)
        self.box_combo.setCurrentIndex(0)
        self.buff_combo.setCurrentIndex(0)
        self.estimate_threshold_spin.setValue(0)
        self.cells_threshold_spin.setValue(0)
        self.value_stack.setCurrentIndex(0)
        self._refresh_enabled()

    # ------------------------------------------------------------------ 构建
    def _build_shape_page(self) -> QWidget:
        prefix: str = self._prefix
        page: QWidget = QWidget(self)
        page.setObjectName(f"{prefix}_shape_page")
        layout: QVBoxLayout = QVBoxLayout(page)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(4)
        self.shape_any_check = QCheckBox("不限制（任意轮廓；勾选后将清空并禁用具体项）", page)
        self.shape_any_check.setObjectName(f"{prefix}_shape_any_check")
        self.shape_any_check.setAccessibleName("存在轮廓：不限制")
        self.shape_any_check.setChecked(True)
        self.shape_any_check.toggled.connect(self._on_shape_any_toggled)
        layout.addWidget(self.shape_any_check)

        grid_widget: QWidget = QWidget(page)
        grid: QGridLayout = QGridLayout(grid_widget)
        grid.setContentsMargins(4, 2, 4, 2)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(2)
        for index, shape in enumerate(ALL_GRID_SHAPES):
            checkbox: QCheckBox = QCheckBox(f"{shape.rows}×{shape.cols}", grid_widget)
            checkbox.setObjectName(
                f"{prefix}_shape_{shape.rows}x{shape.cols}_check"
            )
            checkbox.setAccessibleName(
                f"存在轮廓 {shape.rows}×{shape.cols}（行×列，共 {shape.cells} 格）"
            )
            checkbox.setChecked(False)
            checkbox.toggled.connect(
                lambda checked, value=shape: self._on_shape_specific_toggled(
                    value, checked
                )
            )
            grid.addWidget(checkbox, index // 5, index % 5)
            self._shape_checks[shape] = checkbox
        layout.addWidget(grid_widget)
        return page

    def _build_quality_page(self) -> QWidget:
        prefix: str = self._prefix
        page: QWidget = QWidget(self)
        page.setObjectName(f"{prefix}_quality_page")
        layout: QVBoxLayout = QVBoxLayout(page)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(4)
        self.quality_any_check = QCheckBox("不限制（任意品质；勾选后将清空并禁用具体项）", page)
        self.quality_any_check.setObjectName(f"{prefix}_quality_any_check")
        self.quality_any_check.setAccessibleName("存在品质：不限制")
        self.quality_any_check.setChecked(True)
        self.quality_any_check.toggled.connect(self._on_quality_any_toggled)
        layout.addWidget(self.quality_any_check)

        grid_widget: QWidget = QWidget(page)
        grid: QGridLayout = QGridLayout(grid_widget)
        grid.setContentsMargins(4, 2, 4, 2)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(2)
        for index, quality in enumerate(QUALITY_OPTIONS):
            checkbox: QCheckBox = QCheckBox(quality.value, grid_widget)
            checkbox.setObjectName(f"{prefix}_quality_{quality.name.lower()}_check")
            checkbox.setAccessibleName(f"存在品质 {quality.value}")
            checkbox.setChecked(False)
            checkbox.toggled.connect(
                lambda checked, value=quality: self._on_quality_specific_toggled(
                    value, checked
                )
            )
            grid.addWidget(checkbox, index // 6, index % 6)
            self._quality_checks[quality] = checkbox
        layout.addWidget(grid_widget)
        return page

    def _build_box_page(self) -> QWidget:
        prefix: str = self._prefix
        page: QWidget = QWidget(self)
        page.setObjectName(f"{prefix}_box_page")
        layout: QHBoxLayout = QHBoxLayout(page)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(8)
        layout.addWidget(QLabel("箱子为：", page))
        self.box_combo = QComboBox(page)
        self.box_combo.setObjectName(f"{prefix}_box_combo")
        self.box_combo.setAccessibleName("箱子类型条件：与所选箱子类型相等")
        for box in BOX_OPTIONS:
            self.box_combo.addItem("不限制" if box is None else box.value)
        self.box_combo.setCurrentIndex(0)
        self.box_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToContents
        )
        layout.addWidget(self.box_combo)
        layout.addStretch(1)
        return page

    def _build_buff_page(self) -> QWidget:
        prefix: str = self._prefix
        page: QWidget = QWidget(self)
        page.setObjectName(f"{prefix}_buff_page")
        layout: QHBoxLayout = QHBoxLayout(page)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(8)
        layout.addWidget(QLabel("场地 buff 为：", page))
        self.buff_combo = QComboBox(page)
        self.buff_combo.setObjectName(f"{prefix}_buff_combo")
        self.buff_combo.setAccessibleName("场地 buff 条件：与所选场地 buff 相等")
        for buff in BUFF_OPTIONS:
            self.buff_combo.addItem("不限制" if buff is None else buff.value)
        self.buff_combo.setCurrentIndex(0)
        self.buff_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToContents
        )
        layout.addWidget(self.buff_combo)
        layout.addStretch(1)
        return page

    def _build_estimate_page(self) -> QWidget:
        prefix: str = self._prefix
        page: QWidget = QWidget(self)
        page.setObjectName(f"{prefix}_estimate_page")
        layout: QHBoxLayout = QHBoxLayout(page)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(8)
        layout.addWidget(QLabel("系统估价严格大于：", page))
        self.estimate_threshold_spin = _make_threshold_spin(
            page,
            object_name=f"{prefix}_estimate_threshold_spin",
            maximum=_ESTIMATE_THRESHOLD_MAX,
            single_step=10_000,
            accessible_name="系统估价大于：整数阈值（0 = 不设限）",
        )
        layout.addWidget(self.estimate_threshold_spin)
        layout.addWidget(QLabel("（0 = 不设限）", page))
        layout.addStretch(1)
        return page

    def _build_cells_page(self) -> QWidget:
        prefix: str = self._prefix
        page: QWidget = QWidget(self)
        page.setObjectName(f"{prefix}_cells_page")
        layout: QHBoxLayout = QHBoxLayout(page)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(8)
        layout.addWidget(QLabel("总格数严格大于：", page))
        self.cells_threshold_spin = _make_threshold_spin(
            page,
            object_name=f"{prefix}_cells_threshold_spin",
            maximum=_CELLS_THRESHOLD_MAX,
            single_step=1,
            accessible_name="总格数大于：整数阈值（0 = 不设限）",
        )
        layout.addWidget(self.cells_threshold_spin)
        layout.addWidget(QLabel("（0 = 不设限）", page))
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ 联动
    def _on_enable_toggled(self, checked: bool) -> None:
        if self._updating:
            return
        self._refresh_enabled()

    def _on_kind_changed(self, index: int) -> None:
        if self._updating:
            return
        if 0 <= index < len(self._pages):
            self.value_stack.setCurrentIndex(index)
        self._refresh_enabled()

    def _on_shape_any_toggled(self, checked: bool) -> None:
        if self._updating:
            return
        if checked:
            self._updating = True
            try:
                for checkbox in self._shape_checks.values():
                    checkbox.blockSignals(True)
                    checkbox.setChecked(False)
                    checkbox.blockSignals(False)
            finally:
                self._updating = False
        self._refresh_enabled()

    def _on_shape_specific_toggled(self, shape: GridShape, checked: bool) -> None:
        if self._updating:
            return
        if checked and self.shape_any_check.isChecked():
            self._updating = True
            try:
                self.shape_any_check.setChecked(False)
            finally:
                self._updating = False
        self._refresh_enabled()

    def _on_quality_any_toggled(self, checked: bool) -> None:
        if self._updating:
            return
        if checked:
            self._updating = True
            try:
                for checkbox in self._quality_checks.values():
                    checkbox.blockSignals(True)
                    checkbox.setChecked(False)
                    checkbox.blockSignals(False)
            finally:
                self._updating = False
        self._refresh_enabled()

    def _on_quality_specific_toggled(self, quality: Quality, checked: bool) -> None:
        if self._updating:
            return
        if checked and self.quality_any_check.isChecked():
            self._updating = True
            try:
                self.quality_any_check.setChecked(False)
            finally:
                self._updating = False
        self._refresh_enabled()

    def _refresh_enabled(self) -> None:
        row_on: bool = bool(self.enable_check.isChecked())
        current: int = self.kind_combo.currentIndex()
        self.kind_combo.setEnabled(row_on)
        self.value_stack.setVisible(row_on)
        for index, page in enumerate(self._pages):
            page.setEnabled(row_on and index == current)

        shape_row: bool = row_on and current == _PAGE_SHAPE
        any_shape: bool = bool(self.shape_any_check.isChecked())
        self.shape_any_check.setEnabled(shape_row)
        for checkbox in self._shape_checks.values():
            checkbox.setEnabled(shape_row and not any_shape)

        quality_row: bool = row_on and current == _PAGE_QUALITY
        any_quality: bool = bool(self.quality_any_check.isChecked())
        self.quality_any_check.setEnabled(quality_row)
        for checkbox in self._quality_checks.values():
            checkbox.setEnabled(quality_row and not any_quality)

    # ------------------------------------------------------------------ 读取
    def reset(self) -> None:
        """恢复默认未启用状态（离开条件策略/清空本回合时调用）。"""
        self._updating = True
        try:
            self.enable_check.setChecked(False)
            self.kind_combo.setCurrentIndex(0)
            self.shape_any_check.setChecked(True)
            for checkbox in self._shape_checks.values():
                checkbox.setChecked(False)
            self.quality_any_check.setChecked(True)
            for checkbox in self._quality_checks.values():
                checkbox.setChecked(False)
            self.box_combo.setCurrentIndex(0)
            self.buff_combo.setCurrentIndex(0)
            self.estimate_threshold_spin.setValue(0)
            self.cells_threshold_spin.setValue(0)
            self.value_stack.setCurrentIndex(_PAGE_SHAPE)
        finally:
            self._updating = False
        self._refresh_enabled()

    def build_condition(self) -> ConditionRule | None:
        """启用的行返回 ``ConditionRule(enabled=True, ...)``；未启用返回 None。

        只读取当前类型对应的字段，其余字段保持默认空值；不会修改任何控件。
        """
        if not self.enable_check.isChecked():
            return None
        index: int = self.kind_combo.currentIndex()
        if not 0 <= index < len(CONDITION_KIND_OPTIONS):
            raise AutoFormError(
                f"R{self._round_no} 条件 {self._row_no} 的类型选择无效，请重新选择。"
            )
        kind: ConditionKind = CONDITION_KIND_OPTIONS[index][0]
        if kind is ConditionKind.SHAPE_EXISTS:
            if self.shape_any_check.isChecked():
                shapes: tuple[GridShape, ...] = ()
            else:
                shapes = tuple(
                    shape
                    for shape, checkbox in self._shape_checks.items()
                    if checkbox.isChecked()
                )
            return ConditionRule(kind=kind, enabled=True, shapes=shapes)
        if kind is ConditionKind.QUALITY_EXISTS:
            if self.quality_any_check.isChecked():
                qualities: tuple[Quality, ...] = ()
            else:
                qualities = tuple(
                    quality
                    for quality, checkbox in self._quality_checks.items()
                    if checkbox.isChecked()
                )
            return ConditionRule(kind=kind, enabled=True, qualities=qualities)
        if kind is ConditionKind.BOX_IS:
            box: BoxType | None = BOX_OPTIONS[self.box_combo.currentIndex()]
            return ConditionRule(kind=kind, enabled=True, box=box)
        if kind is ConditionKind.BUFF_IS:
            buff: FieldBuff | None = BUFF_OPTIONS[self.buff_combo.currentIndex()]
            return ConditionRule(kind=kind, enabled=True, buff=buff)
        if kind is ConditionKind.SYSTEM_ESTIMATE_ABOVE:
            return ConditionRule(
                kind=kind,
                enabled=True,
                threshold=self.estimate_threshold_spin.value(),
            )
        if kind is ConditionKind.TOTAL_CELLS_ABOVE:
            return ConditionRule(
                kind=kind,
                enabled=True,
                threshold=self.cells_threshold_spin.value(),
            )
        raise AutoFormError(
            f"R{self._round_no} 条件 {self._row_no} 的类型不受支持，请重新选择。"
        )


def _make_threshold_spin(
    parent: QWidget,
    *,
    object_name: str,
    maximum: int,
    single_step: int,
    accessible_name: str,
) -> QSpinBox:
    spin: QSpinBox = QSpinBox(parent)
    spin.setObjectName(object_name)
    spin.setAccessibleName(accessible_name)
    spin.setRange(0, maximum)
    spin.setSingleStep(single_step)
    spin.setValue(0)
    spin.setGroupSeparatorShown(True)
    return spin


class RoundPolicyPanel(QWidget):
    """一个回合（R1~R5）的完整道具策略编辑面板。

    对外行为（全部联动均由本控件维护）：
    - 未选任何道具：使用方式 combo 置灰并强制“不使用道具”；
    - 选中道具：若原为“不使用道具”自动切到“直接按顺序使用”；
    - 用户手动切到“不使用道具”：清空主选、候补、条件（条件行恢复默认）；
    - “直接按顺序使用”：只使用主选，候补与条件区隐藏、清空；collect 只带主选；
    - “条件使用”：显示候补与条件区；可只保留候补（主选为空）仍合法；
    - 取消最后一个道具：回到“不使用道具”，使用方式置灰；
    - 仪器组变更：主选/候补（含隐藏的候补）中不属于新组的道具被移除，
      随后重新校正使用方式、可见性与禁用状态。

    每回合 objectName 前缀 ``r{round_no}``：``..._mode_combo``、
    ``..._primary_list``、``..._fallback_list``、``..._combinator_combo``、
    ``..._condition_container``、``..._fallback_container``、``..._cond{k}_*``。
    """

    mode_combo: QComboBox
    primary_list: OrderedInstrumentList
    fallback_list: OrderedInstrumentList
    combinator_combo: QComboBox
    condition_rows: tuple[ConditionRowWidget, ...]
    primary_group: QGroupBox
    fallback_container: QGroupBox
    condition_container: QGroupBox
    primary_summary_label: QLabel
    fallback_summary_label: QLabel
    mode_help_label: QLabel

    round_no: int
    _available: tuple[InstrumentId, ...]
    _busy: bool

    def __init__(
        self,
        round_no: int,
        group: InstrumentGroup,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.round_no = round_no
        self._available = group.instruments
        self._busy = False
        self.setObjectName(f"r{round_no}_policy_panel")

        root: QVBoxLayout = QVBoxLayout(self)
        root.setContentsMargins(6, 8, 6, 8)
        root.setSpacing(8)

        mode_row: QHBoxLayout = QHBoxLayout()
        mode_row.setSpacing(8)
        mode_row.addWidget(QLabel(f"R{round_no} 使用方式：", self))
        self.mode_combo = QComboBox(self)
        self.mode_combo.setObjectName(f"r{round_no}_mode_combo")
        self.mode_combo.setAccessibleName(f"R{round_no} 道具使用方式")
        for label, _ in _MODE_OPTIONS:
            self.mode_combo.addItem(label)
        self.mode_combo.setCurrentIndex(0)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        mode_row.addWidget(self.mode_combo)
        mode_row.addStretch(1)
        root.addLayout(mode_row)

        self.mode_help_label = make_hint_label(
            "未选任何道具时使用方式置灰并强制“不使用道具”；勾选任一道具会自动切换为"
            "“直接按顺序使用”。手动选“不使用道具”会清空本回合主选、候补与条件。"
            "“直接按顺序使用”只能配置主选；“条件使用”才显示候补与条件区。",
            f"r{round_no}_mode_help_label",
            self,
        )
        root.addWidget(self.mode_help_label)

        # ── 主选 ─────────────────────────────────────────────────────
        self.primary_group = QGroupBox(
            f"R{round_no} 主选道具（有序；勾选先后即顺序）", self
        )
        self.primary_group.setObjectName(f"r{round_no}_primary_group")
        primary_layout: QVBoxLayout = QVBoxLayout(self.primary_group)
        primary_layout.setContentsMargins(10, 12, 10, 10)
        primary_layout.setSpacing(4)
        primary_layout.addWidget(
            make_hint_label(
                "勾选先后即顺序，顺序号显示为 1.、2.…；取消后重新勾选会排到最后；"
                "可用每行“上移/下移”调整。每回合最多使用一件：取本分支中按顺序"
                "第一个本局尚未使用的道具。",
                f"r{round_no}_primary_help_label",
                self.primary_group,
            )
        )
        self.primary_list = OrderedInstrumentList(
            group.instruments,
            name_prefix=f"r{round_no}_primary",
            parent=self.primary_group,
        )
        primary_layout.addWidget(self.primary_list)
        self.primary_summary_label = make_hint_label(
            "",
            f"r{round_no}_primary_summary_label",
            self.primary_group,
        )
        primary_layout.addWidget(self.primary_summary_label)
        root.addWidget(self.primary_group)

        # ── 候补（仅条件使用）────────────────────────────────────────
        self.fallback_container = QGroupBox(
            f"R{round_no} 候补道具（条件不满足时使用；可为空 = 不用道具）", self
        )
        self.fallback_container.setObjectName(f"r{round_no}_fallback_container")
        fallback_layout: QVBoxLayout = QVBoxLayout(self.fallback_container)
        fallback_layout.setContentsMargins(10, 12, 10, 10)
        fallback_layout.setSpacing(4)
        fallback_layout.addWidget(
            make_hint_label(
                "候补只在“条件使用”且条件不满足时生效；各自按勾选顺序排列，"
                "不满足条件时取候补中第一个本局尚未使用的道具；候补为空时明确"
                "不使用道具。",
                f"r{round_no}_fallback_help_label",
                self.fallback_container,
            )
        )
        self.fallback_list = OrderedInstrumentList(
            group.instruments,
            name_prefix=f"r{round_no}_fallback",
            parent=self.fallback_container,
        )
        fallback_layout.addWidget(self.fallback_list)
        self.fallback_summary_label = make_hint_label(
            "未选择候补：条件不满足时不使用道具。",
            f"r{round_no}_fallback_summary_label",
            self.fallback_container,
        )
        fallback_layout.addWidget(self.fallback_summary_label)
        root.addWidget(self.fallback_container)

        # ── 条件（仅条件使用）────────────────────────────────────────
        self.condition_container = QGroupBox(
            f"R{round_no} 条件（仅“条件使用”生效；每回合最多 3 行，只有启用行参与）",
            self,
        )
        self.condition_container.setObjectName(f"r{round_no}_condition_container")
        condition_layout: QVBoxLayout = QVBoxLayout(self.condition_container)
        condition_layout.setContentsMargins(10, 12, 10, 10)
        condition_layout.setSpacing(6)

        combinator_row: QHBoxLayout = QHBoxLayout()
        combinator_row.setSpacing(8)
        combinator_row.addWidget(QLabel("条件组合：", self.condition_container))
        self.combinator_combo = QComboBox(self.condition_container)
        self.combinator_combo.setObjectName(f"r{round_no}_combinator_combo")
        self.combinator_combo.setAccessibleName(f"R{round_no} 启用条件的组合方式")
        for label, _ in _COMBINATOR_OPTIONS:
            self.combinator_combo.addItem(label)
        self.combinator_combo.setCurrentIndex(0)
        combinator_row.addWidget(self.combinator_combo)
        combinator_row.addStretch(1)
        condition_layout.addLayout(combinator_row)

        condition_layout.addWidget(
            make_hint_label(
                "同时满足（ALL）：所有启用条件都成立才走主选；任一满足（ANY）："
                "任一启用条件成立即走主选。R2 起，没有任何启用条件时视为条件成立，"
                "直接按主选执行；启用但全部字段未设置的行恒真（仅 R2 起），在"
                "“任一满足”下会让整个条件成立——请只启用真正需要的行（默认全部"
                "未启用）。R1 没有上一回合，条件策略一律不满足（无论是否启用条件、"
                "条件是否为空）。条件满足走主选（主选为空则不用）；不满足走候补"
                "（候补为空则不用）。",
                f"r{round_no}_combinator_help_label",
                self.condition_container,
            )
        )
        rows: list[ConditionRowWidget] = []
        for row_no in range(1, 4):
            row_widget: ConditionRowWidget = ConditionRowWidget(
                round_no, row_no, self.condition_container
            )
            rows.append(row_widget)
            condition_layout.addWidget(row_widget)
        self.condition_rows = tuple(rows)
        root.addWidget(self.condition_container)

        self.primary_list.order_changed.connect(self._on_selection_changed)
        self.fallback_list.order_changed.connect(self._on_selection_changed)
        self._reconcile()

    # ------------------------------------------------------------------ 状态
    def _current_mode(self) -> InstrumentPolicyMode:
        index: int = self.mode_combo.currentIndex()
        if 0 <= index < len(_MODE_OPTIONS):
            return _MODE_OPTIONS[index][1]
        return InstrumentPolicyMode.NONE

    def _reset_conditions(self) -> None:
        for row in self.condition_rows:
            row.reset()

    def _on_selection_changed(self) -> None:
        if self._busy:
            return
        self._reconcile()

    def _on_mode_changed(self, index: int) -> None:
        if self._busy:
            return
        if not 0 <= index < len(_MODE_OPTIONS):
            self._reconcile()
            return
        new_mode: InstrumentPolicyMode = _MODE_OPTIONS[index][1]
        if new_mode is InstrumentPolicyMode.NONE:
            self._busy = True
            try:
                self.primary_list.clear()
                self.fallback_list.clear()
                self._reset_conditions()
            finally:
                self._busy = False
            self._reconcile()
            return
        if new_mode is InstrumentPolicyMode.DIRECT:
            if not self.primary_list.checked_ids():
                # 没有主选不能“直接使用”（例如只有候补）：回到合法模式，保留候补。
                self._reconcile()
                return
            self._busy = True
            try:
                self.fallback_list.clear()
                self._reset_conditions()
            finally:
                self._busy = False
            self._reconcile()
            return
        # CONDITIONAL：必须有主选或候补；否则 _reconcile 会回到 NONE。
        self._reconcile()

    def _reconcile(self) -> None:
        """把使用方式、可见性、置灰状态调整到与当前勾选一致（幂等）。"""
        if self._busy:
            return
        self._busy = True
        try:
            primary: tuple[InstrumentId, ...] = self.primary_list.checked_ids()
            fallback: tuple[InstrumentId, ...] = self.fallback_list.checked_ids()
            has_primary: bool = bool(primary)
            has_fallback: bool = bool(fallback)
            mode: InstrumentPolicyMode = self._current_mode()
            target: InstrumentPolicyMode
            if not has_primary and not has_fallback:
                target = InstrumentPolicyMode.NONE
            elif mode is InstrumentPolicyMode.NONE:
                target = (
                    InstrumentPolicyMode.DIRECT
                    if has_primary
                    else InstrumentPolicyMode.CONDITIONAL
                )
            elif mode is InstrumentPolicyMode.DIRECT and not has_primary:
                target = (
                    InstrumentPolicyMode.CONDITIONAL
                    if has_fallback
                    else InstrumentPolicyMode.NONE
                )
            else:
                target = mode

            if target is not mode:
                self.mode_combo.setCurrentIndex(_mode_index(target))

            if target is InstrumentPolicyMode.NONE:
                if self.primary_list.checked_ids() or self.fallback_list.checked_ids():
                    self.primary_list.clear()
                    self.fallback_list.clear()
                self._reset_conditions()
            elif target is InstrumentPolicyMode.DIRECT:
                # 直接使用只能有主选：隐藏的候补/条件状态一律清空，避免被带入策略。
                if self.fallback_list.checked_ids():
                    self.fallback_list.clear()
                self._reset_conditions()

            show_conditional: bool = target is InstrumentPolicyMode.CONDITIONAL
            self.fallback_container.setVisible(show_conditional)
            self.condition_container.setVisible(show_conditional)
            self.fallback_container.setEnabled(show_conditional)
            self.condition_container.setEnabled(show_conditional)
            self.mode_combo.setEnabled(target is not InstrumentPolicyMode.NONE)
            self._update_summaries(target)
        finally:
            self._busy = False

    def refresh_state(self) -> None:
        """重新计算联动置灰/可见性（解锁表单、重复调用均安全；不改用户有效配置）。"""
        self._reconcile()

    def _update_summaries(self, mode: InstrumentPolicyMode) -> None:
        if mode is InstrumentPolicyMode.NONE:
            self.primary_summary_label.setText(
                "尚未选择道具：本回合不使用道具。勾选下方主选道具后，会自动切换为"
                "“直接按顺序使用”。"
            )
        elif mode is InstrumentPolicyMode.DIRECT:
            self.primary_summary_label.setText(
                "直接使用：按勾选顺序使用主选，取本局尚未使用的第一个。"
            )
        else:
            self.primary_summary_label.setText(
                "条件满足时按勾选顺序使用主选（取本局尚未使用的第一个）；"
                "主选为空时条件满足也不使用道具，直接走候补。"
            )
        if self.fallback_list.checked_ids():
            self.fallback_summary_label.setText(
                "条件不满足时按勾选顺序使用候补（取本局尚未使用的第一个）。"
            )
        else:
            self.fallback_summary_label.setText(
                "未选择候补：条件不满足时不使用道具。"
            )

    # ------------------------------------------------------------------ 外部
    def set_instrument_group(self, group: InstrumentGroup) -> tuple[InstrumentId, ...]:
        """切换仪器组：移除主选/候补中的失效项并重新校正；返回被移除项。"""
        self._busy = True
        try:
            removed_primary: tuple[InstrumentId, ...] = (
                self.primary_list.set_available_instruments(group.instruments)
            )
            removed_fallback: tuple[InstrumentId, ...] = (
                self.fallback_list.set_available_instruments(group.instruments)
            )
        finally:
            self._busy = False
        self._available = group.instruments
        self._reconcile()
        return removed_primary + removed_fallback

    def collect_policy(self) -> InstrumentPolicy:
        """把当前控件状态精确映射为 ``InstrumentPolicy``（不修改控件）。

        - NONE：恒 ``no_instrument()``（隐藏控件状态一律忽略）；
        - DIRECT：只用主选，fallback/conditions 为空、combinator=ALL；
        - CONDITIONAL：主选/候补有序 + 启用条件（0~3 行）+ 组合方式。
        内部不一致（例如直接使用却无主选）抛 ``AutoFormError``。
        """
        mode: InstrumentPolicyMode = self._current_mode()
        primary: tuple[InstrumentId, ...] = self.primary_list.checked_ids()
        fallback: tuple[InstrumentId, ...] = self.fallback_list.checked_ids()
        for instrument in primary + fallback:
            if instrument not in self._available:
                raise AutoFormError(
                    f"R{self.round_no} 的道具“{instrument.value}”不属于当前仪器组，"
                    "请重新选择。"
                )
        if mode is InstrumentPolicyMode.NONE:
            return no_instrument()
        if mode is InstrumentPolicyMode.DIRECT:
            if not primary:
                raise AutoFormError(
                    f"R{self.round_no} 选择了“直接按顺序使用”，但还没有主选道具；"
                    "请勾选主选道具或切换使用方式。"
                )
            try:
                return InstrumentPolicy(mode=mode, primary_order=primary)
            except ValueError as exc:
                raise AutoFormError(
                    f"R{self.round_no} 的“直接使用”策略无效：{exc}"
                ) from exc
        if not primary and not fallback:
            raise AutoFormError(
                f"R{self.round_no} 选择了“条件使用”，但主选与候补都为空；"
                "请至少选择一个道具，或切换为“不使用道具”。"
            )
        try:
            conditions: list[ConditionRule] = []
            for row in self.condition_rows:
                condition: ConditionRule | None = row.build_condition()
                if condition is not None:
                    conditions.append(condition)
            combinator_index: int = self.combinator_combo.currentIndex()
            if not 0 <= combinator_index < len(_COMBINATOR_OPTIONS):
                raise AutoFormError(
                    f"R{self.round_no} 的条件组合方式选择无效，请重新选择。"
                )
            combinator: ConditionCombinator = _COMBINATOR_OPTIONS[combinator_index][1]
            return InstrumentPolicy(
                mode=mode,
                primary_order=primary,
                fallback_order=fallback,
                conditions=tuple(conditions),
                combinator=combinator,
            )
        except AutoFormError:
            raise
        except (ValueError, IndexError) as exc:
            raise AutoFormError(
                f"R{self.round_no} 的“条件使用”策略无效：{exc}"
            ) from exc
