"""自动拍卖页 offscreen UI 自动化测试。

只构造真实 ``ModelCatalog`` / ``RunConfigDraft`` / ``build_run_config`` 与假的
``RunSnapshot`` / ``RunEvent``；不启动线程、不弹模态框、不读写游戏或数据库。
测试顶部在导入 PySide6 之前设置 ``QT_QPA_PLATFORM=offscreen``。
"""

from __future__ import annotations

import dataclasses
import os
import unittest
from typing import TypeVar

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QObject, Qt, QThread
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QGroupBox,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollBar,
    QSpinBox,
    QTabWidget,
    QToolButton,
    QToolTip,
    QWidget,
)

from nte_auction.app.budget import SpecialBudgetItem
from nte_auction.app.config_builder import (
    BiddingSettingsDraft,
    BuiltRun,
    ConfigBuildError,
    RunConfigDraft,
    SpecialItemBudget,
    build_bidding_settings,
    build_run_config,
)
from nte_auction.app.model_catalog import (
    BiddingModelInfo,
    ModelCatalog,
    ValuationConfigOption,
    ValuationModelInfo,
)
from nte_auction.domain.config import (
    ConditionRule,
    InstrumentPolicy,
    RunConfig,
    no_instrument,
)
from nte_auction.domain.enums import (
    BoxType,
    ConditionCombinator,
    ConditionKind,
    EventKind,
    ExitStrategy,
    InstrumentGroup,
    InstrumentId,
    InstrumentPolicyMode,
    RoundState,
    RunEndReason,
    RunStatus,
    SessionState,
    Venue,
)
from nte_auction.domain.records import RunEvent, RunSnapshot
from nte_auction.models.bidding import AssistantRole
from nte_auction.models.bidding.simple_linear import SimpleLinearSettings
from nte_auction.models.catalog import Quality
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.geometry import ALL_GRID_SHAPES, GridShape
from nte_auction.models.snapshot import ModelSnapshot
from nte_auction.ui.auto_auction_page import (
    IDLE_STATUS,
    NO_EVENT_TEXT,
    ROUND_STATE_TEXT,
    RUN_END_REASON_TEXT,
    RUN_STATUS_TEXT,
    SESSION_STATE_TEXT,
    STOPPING_STATUS,
    AutoAuctionPage,
    AutoFormError,
    describe_phase,
    round_state_text,
    run_end_reason_text,
    run_status_text,
    session_state_text,
)
from nte_auction.ui.auto_widgets import (
    CollapsibleSection,
    ConditionRowWidget,
    HelpIcon,
    OrderedInstrumentList,
    RoundPolicyPanel,
)
from tests.auto_ui_test_helpers import make_event, make_snapshot

_W = TypeVar("_W", bound=QObject)

_MODE_TEXT: dict[InstrumentPolicyMode, str] = {
    InstrumentPolicyMode.NONE: "不使用",
    InstrumentPolicyMode.DIRECT: "直接使用",
    InstrumentPolicyMode.CONDITIONAL: "条件使用",
}

_EXIT_TEXT: dict[ExitStrategy, str] = {
    ExitStrategy.NEVER: "始终不退出",
    ExitStrategy.MODEL_SUGGESTION: "信任模型建议",
    ExitStrategy.THRESHOLD_PER_ROUND: "按回合系统估价阈值",
}

_KIND_TEXT: dict[ConditionKind, str] = {
    ConditionKind.SHAPE_EXISTS: "存在轮廓",
    ConditionKind.QUALITY_EXISTS: "存在品质",
    ConditionKind.BOX_IS: "箱子类型",
    ConditionKind.BUFF_IS: "场地 buff",
    ConditionKind.SYSTEM_ESTIMATE_ABOVE: "系统估价大于",
    ConditionKind.TOTAL_CELLS_ABOVE: "总格数大于",
}

_GROUP = InstrumentGroup.GENERAL_ADVANCED
_GROUP_INSTRUMENTS: tuple[InstrumentId, ...] = _GROUP.instruments
_GOLD_TOTAL: InstrumentId = InstrumentId.GOLD_TOTAL
_GOLD_CELLS: InstrumentId = InstrumentId.GOLD_CELLS
_LARGE_APPRAISAL: InstrumentId = InstrumentId.LARGE_APPRAISAL
_LARGE_SIZE: InstrumentId = InstrumentId.LARGE_SIZE
_LARGE_IDENTIFY: InstrumentId = InstrumentId.LARGE_IDENTIFY
_TWO_CELL_AVERAGE: InstrumentId = InstrumentId.TWO_CELL_AVERAGE

_BIDDING_SETTINGS_FIELD_NAMES: tuple[str, ...] = (
    "exit_small_grid_max",
    "exit_low_mean_max",
    "exit_street_premium",
    "exit_unknown_ratio",
    "dark_bid_percentages",
    "opening_h_ratios",
    "opening_h_probabilities",
    "opponent_scenario_probabilities",
    "first_raise_ratio",
    "high_extra_raise_ratio",
    "trend_weight",
)

_EXPECTED_VALUATION_DESCRIPTION: str = (
    "根据已见藏品、道具和公开信息，估算本局藏品总价值均值。"
)
_EXPECTED_BIDDING_DESCRIPTION: str = (
    "根据自身估价、对手出价和公共预算计算报价，并给出退出建议。"
)

_FIXED_HELP_TOOLTIPS: dict[str, str] = {
    "valuation_help_button": "估价模型基于自身技能，道具和网格信息对当局藏品的估价",
    "bidding_help_button": "出价模型基于自身估价和对手价格进行出价",
    "budget_ratio_help_button": "意思同出价修正值",
    "budget_offset_help_button": (
        "调整系统的出价上限：系统最高出价=预估价 + 预估价*出价修正系数 + 出价修正值。"
        "当和路人黏在一起时这个值也许有用，但是建议慎用：正值可提高拿仓率，但是亏损风险高；"
        "负值可能留利润空间，拿仓率会降低。"
    ),
    "special_budget_help_button": "和路人抢大红时的亏损预算",
    "report_help_button": (
        "点击举报按钮可以查看路人是否退出，进而可能影响程序出价。但是会延迟程序出价时间"
    ),
}
_USE_HELP_TOOLTIP: str = "系统将尝试按照顺序使用第一个未被使用的道具"
_CELLS_HELP_TOOLTIP: str = "未公布藏品总格数为算法估计值，可能不准"


def _expected_help_tooltips() -> dict[str, str]:
    """所有帮助按钮对象名 → 提示词原文（26 个）。"""

    expected: dict[str, str] = dict(_FIXED_HELP_TOOLTIPS)
    for round_no in range(1, 6):
        expected[f"r{round_no}_use_help_button"] = _USE_HELP_TOOLTIP
        for row_no in range(1, 4):
            expected[f"r{round_no}_cond{row_no}_cells_help_button"] = (
                _CELLS_HELP_TOOLTIP
            )
    return expected


class AutoPageTestBase(unittest.TestCase):
    """共享一个 QApplication 与只读 ModelCatalog；每个测试新建并销毁页面。"""

    app: QApplication
    catalog: ModelCatalog

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.app = QApplication.instance() or QApplication([])
        cls.catalog = ModelCatalog.load_default()

    def setUp(self) -> None:
        super().setUp()
        self.page = AutoAuctionPage(self.catalog)

    def tearDown(self) -> None:
        try:
            self.page.close()
            self.page.deleteLater()
            self.app.processEvents()
        finally:
            super().tearDown()

    # ------------------------------------------------------------------ 查找
    def _child(self, widget_type: type[_W], name: str) -> _W:
        widget: _W | None = self.page.findChild(widget_type, name)
        if widget is None:
            self.fail(f"找不到 objectName={name!r} 的 {widget_type.__name__}")
        return widget

    def _combo(self, name: str) -> QComboBox:
        return self._child(QComboBox, name)

    def _check(self, name: str) -> QCheckBox:
        return self._child(QCheckBox, name)

    def _spin(self, name: str) -> QSpinBox:
        return self._child(QSpinBox, name)

    def _panel(self, round_no: int = 1) -> RoundPolicyPanel:
        return self.page.round_panels[round_no - 1]

    def _cond(self, round_no: int = 1, row_no: int = 1) -> ConditionRowWidget:
        return self._panel(round_no).condition_rows[row_no - 1]

    def _primary_check(
        self, instrument: InstrumentId, round_no: int = 1
    ) -> QCheckBox:
        return self._check(f"r{round_no}_primary_check_{instrument.name}")

    def _fallback_check(
        self, instrument: InstrumentId, round_no: int = 1
    ) -> QCheckBox:
        return self._check(f"r{round_no}_fallback_check_{instrument.name}")

    def _primary_up(self, instrument: InstrumentId, round_no: int = 1) -> QPushButton:
        return self._child(QPushButton, f"r{round_no}_primary_up_{instrument.name}")

    def _primary_down(
        self, instrument: InstrumentId, round_no: int = 1
    ) -> QPushButton:
        return self._child(QPushButton, f"r{round_no}_primary_down_{instrument.name}")

    # ------------------------------------------------------------------ 操作
    def _pump(self, times: int = 3) -> None:
        for _ in range(times):
            QApplication.processEvents()

    def _show_page(self) -> None:
        self.page.resize(1360, 900)
        self.page.show()
        self._pump(4)

    def _texts(self, combo: QComboBox) -> list[str]:
        return [combo.itemText(index) for index in range(combo.count())]

    def _select_role(self, role: AssistantRole = AssistantRole.ADLER) -> None:
        combo: QComboBox = self.page.assistant_combo
        index: int = combo.findText(role.value)
        self.assertGreaterEqual(index, 0, f"角色下拉缺少 {role.value}")
        combo.setCurrentIndex(index)

    def _select_group(self, group: InstrumentGroup) -> None:
        combo: QComboBox = self.page.instrument_group_combo
        index: int = combo.findText(group.value)
        self.assertGreaterEqual(index, 0, f"仪器组下拉缺少 {group.value}")
        combo.setCurrentIndex(index)

    def _select_exit(self, strategy: ExitStrategy) -> None:
        combo: QComboBox = self.page.exit_strategy_combo
        label: str = _EXIT_TEXT[strategy]
        index: int = combo.findText(label)
        self.assertGreaterEqual(index, 0, f"退出策略下拉缺少 {label}")
        combo.setCurrentIndex(index)

    def _select_mode(
        self, mode: InstrumentPolicyMode, round_no: int = 1
    ) -> None:
        combo: QComboBox = self._panel(round_no).mode_combo
        index: int = combo.findText(_MODE_TEXT[mode])
        self.assertGreaterEqual(index, 0, f"使用方式下拉缺少 {_MODE_TEXT[mode]}")
        combo.setCurrentIndex(index)

    def _set_kind(self, row: ConditionRowWidget, kind: ConditionKind) -> None:
        index: int = row.kind_combo.findText(_KIND_TEXT[kind])
        self.assertGreaterEqual(index, 0, f"条件类型下拉缺少 {_KIND_TEXT[kind]}")
        row.kind_combo.setCurrentIndex(index)

    def _enable_condition(
        self,
        round_no: int,
        row_no: int,
        kind: ConditionKind,
        *,
        shapes: tuple[GridShape, ...] = (),
        qualities: tuple[Quality, ...] = (),
        box: BoxType | None = None,
        buff: FieldBuff | None = None,
        threshold: int = 0,
    ) -> ConditionRowWidget:
        row: ConditionRowWidget = self._cond(round_no, row_no)
        row.enable_check.setChecked(True)
        self._set_kind(row, kind)
        prefix: str = f"r{round_no}_cond{row_no}"
        if kind is ConditionKind.SHAPE_EXISTS:
            if shapes:
                row.shape_any_check.setChecked(False)
                for shape in shapes:
                    checkbox: QCheckBox = self._check(
                        f"{prefix}_shape_{shape.rows}x{shape.cols}_check"
                    )
                    checkbox.setChecked(True)
        elif kind is ConditionKind.QUALITY_EXISTS:
            if qualities:
                row.quality_any_check.setChecked(False)
                for quality in qualities:
                    checkbox = self._check(
                        f"{prefix}_quality_{quality.name.lower()}_check"
                    )
                    checkbox.setChecked(True)
        elif kind is ConditionKind.BOX_IS:
            if box is not None:
                index: int = row.box_combo.findText(box.value)
                self.assertGreaterEqual(index, 0)
                row.box_combo.setCurrentIndex(index)
        elif kind is ConditionKind.BUFF_IS:
            if buff is not None:
                index = row.buff_combo.findText(buff.value)
                self.assertGreaterEqual(index, 0)
                row.buff_combo.setCurrentIndex(index)
        elif kind is ConditionKind.SYSTEM_ESTIMATE_ABOVE:
            row.estimate_threshold_spin.setValue(threshold)
        elif kind is ConditionKind.TOTAL_CELLS_ABOVE:
            row.cells_threshold_spin.setValue(threshold)
        return row

    def _draft(self) -> RunConfigDraft:
        return self.page.collect_draft()

    def _build(self) -> BuiltRun:
        return build_run_config(self.page.collect_draft(), catalog=self.catalog)

    def _error_fields(self, exc: ConfigBuildError) -> list[str]:
        return [error.field for error in exc.errors]

    def _require_condition(self, row: ConditionRowWidget) -> ConditionRule:
        """读取启用行生成的 ConditionRule；为 None 时直接让测试失败。"""
        condition: ConditionRule | None = row.build_condition()
        if condition is None:
            self.fail("启用的条件行应当生成 ConditionRule，但得到 None")
        return condition


# ============================================================================
# 构造、默认值、命名、高级区移除与文案契约
# ============================================================================
class AutoPageConstructionTests(AutoPageTestBase):
    def test_initial_state_and_status_area_defaults(self) -> None:
        page: AutoAuctionPage = self.page
        self.assertEqual(page.objectName(), "auto_page")
        self.assertEqual(page.status_label.objectName(), "auto_status_label")
        self.assertEqual(page.status_label.text(), IDLE_STATUS)
        self.assertEqual(page.status_label.text(), "待机")
        self.assertEqual(page.phase_label.text(), "—")
        self.assertEqual(page.round_label.text(), "—")
        self.assertEqual(page.saved_label.text(), "0")
        self.assertEqual(page.end_reason_label.text(), "—")
        self.assertEqual(page.last_event_label.text(), NO_EVENT_TEXT)
        self.assertEqual(page.last_event_label.text(), "—")
        self.assertEqual(page.error_label.text(), "")
        self.assertTrue(page.error_label.isHidden())
        self.assertTrue(page.start_button.isEnabled())
        self.assertEqual(page.start_button.objectName(), "auto_start_button")
        self.assertFalse(page.stop_button.isEnabled())
        self.assertEqual(page.stop_button.text(), "停止")
        self.assertTrue(page.status_label.wordWrap())
        self.assertTrue(page.error_label.wordWrap())
        self.assertEqual(page.start_button.focusPolicy(), Qt.FocusPolicy.StrongFocus)
        self.assertEqual(page.stop_button.focusPolicy(), Qt.FocusPolicy.StrongFocus)
        # 状态区/错误区不依赖 hover；文本可选中。
        self.assertTrue(
            bool(
                page.error_label.textInteractionFlags()
                & Qt.TextInteractionFlag.TextSelectableByMouse
            )
        )
        # 初始没有任何线程/模态弹窗。
        self.assertEqual(page.findChildren(QThread), [])
        self.assertEqual(page.findChildren(QMessageBox), [])

    def test_required_object_names_exist(self) -> None:
        names: tuple[str, ...] = (
            "auto_page",
            "auto_start_button",
            "auto_stop_button",
            "auto_status_label",
            "auto_phase_label",
            "auto_round_label",
            "auto_saved_label",
            "auto_end_reason_label",
            "auto_last_event_label",
            "auto_error_label",
            "auto_pending_clear_checkbox",
            "auto_status_panel",
            "auto_form_scroll",
            "auto_form_root",
            "venue_combo",
            "assistant_combo",
            "instrument_group_combo",
            "valuation_model_combo",
            "valuation_config_combo",
            "valuation_description_label",
            "valuation_help_button",
            "bidding_model_combo",
            "bidding_description_label",
            "bidding_help_button",
            "budget_ratio_spin",
            "budget_ratio_help_button",
            "budget_offset_spin",
            "budget_offset_help_button",
            "special_budget_help_button",
            "special_budget_4_spin",
            "special_budget_7_spin",
            "special_budget_1_spin",
            "special_budget_2_spin",
            "special_budget_3_spin",
            "special_budget_5_spin",
            "exit_strategy_combo",
            "exit_threshold_r1",
            "exit_threshold_r2",
            "exit_threshold_r3",
            "exit_threshold_r4",
            "exit_threshold_r5",
            "exit_threshold_r6",
            "report_check_checkbox",
            "report_help_button",
            "max_games_spin",
            "round_tabs",
            "section_basic_toggle",
            "section_models_toggle",
            "section_budget_toggle",
            "section_exit_toggle",
            "section_instruments_toggle",
            "section_launch_toggle",
            "group_change_hint_label",
            "special_budget_group",
            "exit_threshold_container",
        )
        for name in names:
            with self.subTest(name=name):
                if name == "auto_page":
                    self.assertEqual(self.page.objectName(), "auto_page")
                else:
                    self.assertIsNotNone(
                        self.page.findChild(QWidget, name),
                        f"缺少必需控件 objectName={name}",
                    )
        self.assertEqual(
            tuple(self.page.sections),
            ("basic", "models", "budget", "exit", "instruments", "launch"),
        )
        self.assertTrue(
            self.page.sections["launch"].content.isAncestorOf(self.page.max_games_spin)
        )
        self.assertTrue(
            self.page.sections["launch"].content.isAncestorOf(
                self.page.pending_clear_checkbox
            )
        )
        # 新 UI 已完全移除高级参数区，不允许只删可见按钮而残留控件。
        for widget in self.page.findChildren(QWidget):
            name: str = widget.objectName()
            if name.endswith("_spin") and name.startswith("bidding_"):
                self.fail(f"不应再存在高级参数控件：{name}")
        self.assertNotIn("bidding_advanced", self.page.sections)
        for old_name in (
            "section_bidding_advanced",
            "section_bidding_advanced_content",
            "section_bidding_advanced_toggle",
        ):
            with self.subTest(old_section=old_name):
                self.assertIsNone(self.page.findChild(QWidget, old_name))
        for round_no in range(1, 6):
            prefix: str = f"r{round_no}"
            for suffix in (
                "mode_combo",
                "primary_list",
                "fallback_list",
                "fallback_container",
                "condition_container",
                "combinator_combo",
                "condition_rows",
            ):
                if suffix == "condition_rows":
                    for row_no in range(1, 4):
                        row_widget: QWidget | None = self.page.findChild(
                            QWidget, f"{prefix}_cond{row_no}_row"
                        )
                        self.assertIsInstance(row_widget, ConditionRowWidget)
                    continue
                self.assertIsNotNone(
                    self.page.findChild(QWidget, f"{prefix}_{suffix}"),
                    f"缺少 R{round_no} {suffix}",
                )
            for row_no in range(1, 4):
                row_prefix: str = f"{prefix}_cond{row_no}"
                for suffix in (
                    "enable_check",
                    "kind_combo",
                    "value_stack",
                    "shape_any_check",
                    "quality_any_check",
                    "box_combo",
                    "buff_combo",
                    "estimate_threshold_spin",
                    "cells_threshold_spin",
                ):
                    self.assertIsNotNone(
                        self.page.findChild(QWidget, f"{row_prefix}_{suffix}"),
                        f"缺少 {row_prefix}_{suffix}",
                    )
        # 条件行默认不启用，因此没有 R6 道具页；R6 约束显示在 corner note。
        self.assertEqual(
            [
                self.page.round_tabs.tabText(index)
                for index in range(self.page.round_tabs.count())
            ],
            ["R1", "R2", "R3", "R4", "R5"],
        )
        corner: QWidget | None = self.page.round_tabs.cornerWidget(
            Qt.Corner.TopRightCorner
        )
        self.assertIsInstance(corner, QLabel)
        if isinstance(corner, QLabel):
            self.assertEqual(corner.text(), "R6 不使用道具")

    def test_choice_options_and_initial_selection(self) -> None:
        page: AutoAuctionPage = self.page
        self.assertEqual(
            self._texts(page.venue_combo), [venue.value for venue in Venue]
        )
        self.assertEqual(page.venue_combo.currentIndex(), 0)
        self.assertEqual(self._texts(page.instrument_group_combo),
                         [group.value for group in InstrumentGroup])
        # 选项顺序跟官方 JSON 清单（初级→至尊）；默认选中保持 P6 的高级泛用组。
        self.assertEqual(
            self._texts(page.instrument_group_combo),
            [
                "初级泛用仪器组",
                "高级泛用仪器组",
                "高级品鉴仪器组",
                "超级品鉴仪器组",
                "超级估值仪器组",
                "至尊仪器组",
            ],
        )
        self.assertEqual(page.instrument_group_combo.currentIndex(), 1)
        self.assertEqual(
            page.instrument_group_combo.currentText(), "高级泛用仪器组"
        )
        self.assertEqual(self._texts(page.exit_strategy_combo), [
            "始终不退出",
            "信任模型建议",
            "按回合系统估价阈值",
        ])
        self.assertEqual(page.exit_strategy_combo.currentIndex(), 0)
        self.assertEqual(page.assistant_combo.itemText(0), "请选择角色")
        expected_roles: list[str] = [
            role.value for role in AssistantRole if role is not AssistantRole.UNKNOWN
        ]
        self.assertEqual(self._texts(page.assistant_combo), ["请选择角色"] + expected_roles)
        self.assertEqual(page.assistant_combo.currentIndex(), 0)
        self.assertNotIn("未知", self._texts(page.assistant_combo))
        self.assertNotIn("请选择角色", expected_roles)
        self.assertEqual(
            self._texts(page.valuation_model_combo),
            [model.display_name for model in self.catalog.valuation_models],
        )
        self.assertEqual(
            self._texts(page.bidding_model_combo),
            [model.display_name for model in self.catalog.bidding_models],
        )
        valuation: ValuationModelInfo = self.catalog.valuation_models[0]
        self.assertEqual(
            self._texts(page.valuation_config_combo),
            [option.display_name for option in valuation.configs],
        )
        default_option: ValuationConfigOption = self.catalog.valuation_config(
            valuation.model_id, valuation.default_config_name
        )
        self.assertEqual(page.valuation_config_combo.currentText(), default_option.display_name)
        self.assertEqual(valuation.default_config_name, "standard")
        bidding: BiddingModelInfo = self.catalog.bidding_models[0]
        self.assertEqual(
            page.bidding_model_combo.currentText(),
            bidding.display_name,
        )
        self.assertEqual(bidding.display_name, "线性出价模型")
        self.assertNotIn("simple_linear", page.bidding_model_combo.currentText())
        self.assertEqual(page.valuation_description_label.text(), valuation.description)
        self.assertEqual(page.bidding_description_label.text(), bidding.description)
        self.assertEqual(
            page.report_check_checkbox.text(), "启用路人逃跑判定"
        )
        self.assertEqual(
            page.report_check_checkbox.accessibleName(), "启用路人逃跑判定"
        )
        # 未勾选启动确认、举报默认关闭。
        self.assertFalse(page.pending_clear_checkbox.isChecked())
        self.assertFalse(page.report_check_checkbox.isChecked())
        self.assertFalse(page.pending_clear_confirmed())

    def test_six_special_budgets_use_catalog_order_names_and_limits(self) -> None:
        page: AutoAuctionPage = self.page
        expected_ids: tuple[int, ...] = (4, 7, 1, 2, 3, 5)
        expected_max: dict[int, int] = {
            4: 30_000_000,
            7: 3_000_000,
            1: 10_000_000,
            2: 10_000_000,
            3: 10_000_000,
            5: 10_000_000,
        }
        expected_names: dict[int, str] = {
            4: "碧波天垂",
            7: "「永恒之心」",
            1: "金锦鲤雕像",
            2: "Pendragon模型",
            3: "夜光杯",
            5: "翠刃",
        }
        items: tuple[SpecialBudgetItem, ...] = page.special_budget_items
        self.assertEqual(tuple(item.item_id for item in items), expected_ids)
        self.assertEqual(tuple(page.special_budget_spins.keys()), expected_ids)
        for item in items:
            spin: QSpinBox = page.special_budget_spins[item.item_id]
            self.assertEqual(spin.objectName(), f"special_budget_{item.item_id}_spin")
            self.assertEqual(item.maximum, expected_max[item.item_id])
            self.assertEqual(spin.minimum(), 0)
            self.assertEqual(spin.maximum(), item.maximum)
            self.assertEqual(spin.value(), 0)
            self.assertEqual(item.name, expected_names[item.item_id])
            self.assertIn(f"#{item.item_id}", item.label)

    def test_removed_advanced_controls_still_collect_catalog_defaults(self) -> None:
        page: AutoAuctionPage = self.page
        self._show_page()
        self.assertEqual(
            tuple(page.sections),
            ("basic", "models", "budget", "exit", "instruments", "launch"),
        )
        self.assertNotIn("bidding_advanced", page.sections)
        for old_name in (
            "section_bidding_advanced",
            "section_bidding_advanced_content",
            "section_bidding_advanced_toggle",
            "bidding_help_label",
            "bidding_exit_group",
            "bidding_dark_group",
            "bidding_opening_ratio_group",
            "bidding_probability_group",
            "bidding_raise_group",
        ):
            with self.subTest(old_object=old_name):
                self.assertIsNone(page.findChild(QWidget, old_name))
        for spin in page.findChildren(QAbstractSpinBox):
            self.assertFalse(
                spin.objectName().startswith("bidding_"),
                f"不应存在旧高级参数控件：{spin.objectName()}",
            )

        self.assertEqual(
            {field.name for field in dataclasses.fields(BiddingSettingsDraft)},
            set(_BIDDING_SETTINGS_FIELD_NAMES),
        )
        default_model: BiddingModelInfo = self.catalog.bidding_models[0]
        expected: BiddingSettingsDraft = BiddingSettingsDraft.from_settings(
            default_model.default_settings
        )
        draft: RunConfigDraft = self._build_draft_after_role()
        self.assertEqual(draft.bidding_model_id, default_model.model_id)
        self.assertEqual(draft.bidding_settings, expected)
        built: BuiltRun = self._build()
        self.assertEqual(
            build_bidding_settings(draft.bidding_settings),
            default_model.default_settings,
        )
        self.assertEqual(built.config.bidding_model_id, default_model.model_id)
        snapshot: ModelSnapshot = built.assembly.bidding_snapshot
        self.assertEqual(snapshot.model_id, default_model.model_id)
        parameter_names: set[str] = {
            parameter.name for parameter in snapshot.parameters
        }
        self.assertEqual(parameter_names, set(_BIDDING_SETTINGS_FIELD_NAMES))

    def test_default_settings_follow_catalog_instead_of_hardcoding(self) -> None:
        base_settings: SimpleLinearSettings = self.catalog.bidding_models[0].default_settings
        custom_settings: SimpleLinearSettings = dataclasses.replace(
            base_settings,
            exit_small_grid_max=777,
            exit_low_mean_max=1_234_500,
            exit_street_premium=654_321,
            exit_unknown_ratio=0.234,
            dark_bid_percentages=(40, 50, 60, 70, 80, 90),
            opening_h_ratios=(0.11, 0.22, 0.33),
            opening_h_probabilities=(0.20, 0.30, 0.50),
            opponent_scenario_probabilities=(0.25, 0.35, 0.40),
            first_raise_ratio=0.075,
            high_extra_raise_ratio=0.125,
            trend_weight=0.625,
        )
        custom_model: BiddingModelInfo = dataclasses.replace(
            self.catalog.bidding_models[0], default_settings=custom_settings
        )
        custom_catalog: ModelCatalog = dataclasses.replace(
            self.catalog, bidding_models=(custom_model,)
        )
        expected: BiddingSettingsDraft = BiddingSettingsDraft.from_settings(
            custom_settings
        )
        self.assertNotEqual(
            expected, BiddingSettingsDraft.from_settings(base_settings)
        )

        page = AutoAuctionPage(custom_catalog)
        try:
            page.assistant_combo.setCurrentIndex(
                page.assistant_combo.findText(AssistantRole.ADLER.value)
            )
            draft: RunConfigDraft = page.collect_draft()
            self.assertEqual(draft.bidding_model_id, custom_model.model_id)
            self.assertEqual(draft.bidding_settings, expected)
            built: BuiltRun = build_run_config(draft, catalog=custom_catalog)
            self.assertEqual(
                build_bidding_settings(draft.bidding_settings), custom_settings
            )
            snapshot: ModelSnapshot = built.assembly.bidding_snapshot
            parameters = {parameter.name: parameter for parameter in snapshot.parameters}
            self.assertEqual(
                parameters["exit_small_grid_max"].int_value,
                custom_settings.exit_small_grid_max,
            )
            self.assertEqual(
                parameters["trend_weight"].float_value,
                custom_settings.trend_weight,
            )
            self.assertEqual(
                parameters["dark_bid_percentages"].int_values,
                custom_settings.dark_bid_percentages,
            )
        finally:
            page.close()
            page.deleteLater()
            self._pump(3)

    def _build_draft_after_role(self) -> RunConfigDraft:
        self._select_role()
        return self._draft()

    def test_round_tabs_only_r1_to_r5_and_r6_policy_is_always_none(self) -> None:
        page: AutoAuctionPage = self.page
        tabs: QTabWidget = page.round_tabs
        self.assertEqual(tabs.objectName(), "round_tabs")
        self.assertEqual(tabs.count(), 5)
        self.assertEqual(len(page.round_panels), 5)
        for index in range(tabs.count()):
            self.assertNotIn("R6", tabs.tabText(index))
            self.assertEqual(tabs.tabText(index), f"R{index + 1}")
            self.assertIs(tabs.widget(index), page.round_panels[index])
        corner: QWidget | None = tabs.cornerWidget(Qt.Corner.TopRightCorner)
        self.assertIsInstance(corner, QLabel)
        if isinstance(corner, QLabel):
            self.assertEqual(corner.text(), "R6 不使用道具")
        # 无论如何配置 R1~R5，R6 恒 no_instrument()。
        self._select_role()
        p1: RoundPolicyPanel = self._panel(1)
        p1.primary_list.set_checked_ids([_GOLD_TOTAL])
        self._select_mode(InstrumentPolicyMode.CONDITIONAL, 1)
        p1.fallback_list.set_checked_ids([_GOLD_CELLS])
        self._enable_condition(1, 1, ConditionKind.TOTAL_CELLS_ABOVE, threshold=10)
        self._select_mode(InstrumentPolicyMode.CONDITIONAL, 5)
        self._panel(5).primary_list.set_checked_ids([_LARGE_SIZE])
        draft: RunConfigDraft = self._draft()
        self.assertEqual(len(draft.round_instrument_policies), 6)
        self.assertEqual(draft.round_instrument_policies[5], no_instrument())
        self.assertIs(draft.round_instrument_policies[5].mode, InstrumentPolicyMode.NONE)
        built: BuiltRun = build_run_config(draft, catalog=self.catalog)
        self.assertEqual(built.config.round_instrument_policies[5], no_instrument())
        self.assertEqual(len(built.config.round_instrument_policies), 6)

    def test_ranges_of_form_spins(self) -> None:
        page: AutoAuctionPage = self.page
        ratio: QDoubleSpinBox = page.budget_ratio_spin
        self.assertEqual((ratio.minimum(), ratio.maximum()), (-50.0, 50.0))
        self.assertEqual(ratio.decimals(), 2)
        self.assertEqual(ratio.value(), 0.0)
        offset: QSpinBox = page.budget_offset_spin
        self.assertEqual((offset.minimum(), offset.maximum()), (-500_000, 500_000))
        self.assertEqual(offset.value(), 0)
        max_games: QSpinBox = page.max_games_spin
        self.assertEqual((max_games.minimum(), max_games.maximum()), (0, 999))
        self.assertEqual(max_games.value(), 1)
        for index, spin in enumerate(page.exit_threshold_spins, start=1):
            self.assertEqual(spin.objectName(), f"exit_threshold_r{index}")
            self.assertEqual((spin.minimum(), spin.maximum()), (0, 50_000_000))
            self.assertEqual(spin.value(), 0)
        # 条件阈值范围。
        row: ConditionRowWidget = self._cond(1, 1)
        self.assertEqual(
            (row.estimate_threshold_spin.minimum(), row.estimate_threshold_spin.maximum()),
            (0, 50_000_000),
        )
        self.assertEqual(
            (row.cells_threshold_spin.minimum(), row.cells_threshold_spin.maximum()),
            (0, 250),
        )
        self.assertEqual(row.estimate_threshold_spin.value(), 0)
        self.assertEqual(row.cells_threshold_spin.value(), 0)

    def test_model_descriptions_are_short_user_facing_copy(self) -> None:
        page: AutoAuctionPage = self.page
        self._show_page()
        valuation: ValuationModelInfo = self.catalog.valuation_models[0]
        bidding: BiddingModelInfo = self.catalog.bidding_models[0]
        self.assertEqual(valuation.description, _EXPECTED_VALUATION_DESCRIPTION)
        self.assertEqual(bidding.description, _EXPECTED_BIDDING_DESCRIPTION)
        self.assertIn("均值", valuation.description)
        self.assertIn("预算", bidding.description)

        for label, expected in (
            (page.valuation_description_label, _EXPECTED_VALUATION_DESCRIPTION),
            (page.bidding_description_label, _EXPECTED_BIDDING_DESCRIPTION),
        ):
            with self.subTest(label=label.objectName()):
                self.assertTrue(label.isVisible())
                self.assertEqual(label.text(), expected)
                self.assertEqual(label.property("role"), "description")
                self.assertTrue(label.wordWrap())
                self.assertTrue(
                    bool(
                        label.textInteractionFlags()
                        & Qt.TextInteractionFlag.TextSelectableByMouse
                    ),
                    "模型介绍应可选中复制（QLabel 只读）",
                )
                for old_fragment in (
                    "所见即所得",
                    "仅适配金色加倍",
                    "公共预算不在此模型的私有参数内重复配置",
                    "对手历史出价 H 三档情景",
                    "模型：",
                    "报告统计口径",
                    "校准版本",
                    "quantile=",
                    "model_id=",
                ):
                    with self.subTest(old_fragment=old_fragment):
                        self.assertNotIn(old_fragment, label.text())

    def test_help_buttons_have_exact_tooltips_and_metadata(self) -> None:
        page: AutoAuctionPage = self.page
        self._show_page()
        expected: dict[str, str] = _expected_help_tooltips()
        icons: list[HelpIcon] = page.findChildren(HelpIcon)
        self.assertEqual(len(icons), 26)
        self.assertCountEqual([icon.objectName() for icon in icons], list(expected))
        self.assertEqual(
            sum(icon.objectName().endswith("_use_help_button") for icon in icons), 5
        )
        self.assertEqual(
            sum(icon.objectName().endswith("_cells_help_button") for icon in icons), 15
        )
        for name, tip in expected.items():
            with self.subTest(help_button=name):
                icon: HelpIcon | None = page.findChild(HelpIcon, name)
                self.assertIsNotNone(icon)
                if icon is None:
                    continue
                self.assertIsInstance(icon, QToolButton)
                self.assertEqual(icon.text(), "?")
                self.assertEqual(icon.toolTip(), tip)
                self.assertTrue(icon.property("helpIcon"))
                self.assertEqual(icon.focusPolicy(), Qt.FocusPolicy.StrongFocus)
                self.assertEqual((icon.width(), icon.height()), (20, 20))
                self.assertEqual((icon.minimumWidth(), icon.maximumWidth()), (20, 20))
                self.assertEqual((icon.minimumHeight(), icon.maximumHeight()), (20, 20))
                self.assertTrue(icon.accessibleName().strip())

        # 每回合：1 个使用方式帮助 + 3 个条件行总格数帮助，且都在对应回合面板内。
        for round_no in range(1, 6):
            with self.subTest(round_no=round_no):
                panel: RoundPolicyPanel = page.round_panels[round_no - 1]
                use_icon = panel.findChild(
                    HelpIcon, f"r{round_no}_use_help_button"
                )
                self.assertIsNotNone(use_icon)
                cell_icons: list[HelpIcon] = [
                    icon
                    for icon in panel.findChildren(HelpIcon)
                    if icon.objectName().endswith("_cells_help_button")
                ]
                self.assertEqual(len(cell_icons), 3)
                self.assertEqual(
                    {icon.objectName() for icon in cell_icons},
                    {
                        f"r{round_no}_cond{row_no}_cells_help_button"
                        for row_no in range(1, 4)
                    },
                )
        models_section = page.sections["models"]
        for name in ("valuation_help_button", "bidding_help_button"):
            icon = page.findChild(HelpIcon, name)
            self.assertIsNotNone(icon)
            if icon is not None:
                self.assertTrue(models_section.content.isAncestorOf(icon))

        # 特别预算组已改为普通 QWidget（非 QGroupBox），帮助图标与六个 spin 仍在其内。
        special_group: QWidget | None = page.findChild(
            QWidget, "special_budget_group"
        )
        self.assertIsNotNone(special_group)
        if special_group is not None:
            self.assertNotIsInstance(special_group, QGroupBox)
            self.assertTrue(
                special_group.isAncestorOf(page.special_budget_help_button)
            )
            for spin in page.special_budget_spins.values():
                self.assertTrue(special_group.isAncestorOf(spin))

    def test_help_buttons_focus_click_without_side_effects(self) -> None:
        page: AutoAuctionPage = self.page
        self._show_page()
        self._select_role()
        before: RunConfigDraft = self._draft()

        # 固定的 6 个帮助图标：可见、可聚焦、点击能显示对应提示且不弹模态。
        for name, expected_tip in _FIXED_HELP_TOOLTIPS.items():
            with self.subTest(focus_click=name):
                icon = page.findChild(HelpIcon, name)
                if icon is None:
                    self.fail(f"缺少帮助图标 {name}")
                self.assertTrue(icon.isVisible(), name)
                icon.setFocus()
                self._pump(2)
                self.assertTrue(icon.hasFocus(), f"{name} 应可键盘聚焦")
                icon.click()
                self._pump(2)
                self.assertEqual(QToolTip.text(), expected_tip)
                self.assertIsNone(QApplication.activeModalWidget())

        # 1~5 回合切换后，使用方式帮助分别可见并可聚焦/点击，提示原文一致。
        for index in range(5):
            round_no: int = index + 1
            with self.subTest(use_help=round_no):
                page.round_tabs.setCurrentIndex(index)
                self._pump(3)
                icon = page.round_panels[index].findChild(
                    HelpIcon, f"r{round_no}_use_help_button"
                )
                if icon is None:
                    self.fail(f"缺少 r{round_no}_use_help_button")
                self.assertTrue(icon.isVisible())
                icon.setFocus()
                self._pump(2)
                icon.click()
                self._pump(2)
                self.assertEqual(QToolTip.text(), _USE_HELP_TOOLTIP)

        QToolTip.hideText()
        self._pump(2)
        self.assertEqual(page.findChildren(QMessageBox), [])
        self.assertEqual(self._draft(), before, "点击帮助图标不得改动配置")

    def test_removed_help_labels_absent_and_copy_stays_concise(self) -> None:
        page: AutoAuctionPage = self.page
        self._show_page()
        # 旧的内联帮助/描述标签必须保持删除；现有三个模型 description 是 QLabel 而非旧长帮助。
        old_names = (
            "basic_help_label",
            "budget_formula_label",
            "budget_ratio_help_label",
            "budget_offset_help_label",
            "special_budget_help_label",
            "condition_help_label",
            "exit_help_label",
            "exit_threshold_help_label",
            "report_help_label",
            "instruments_help_label",
            "max_games_help_label",
            "pending_clear_help_label",
            "launch_summary_label",
            "bidding_help_label",
            "bidding_exit_help_label",
            "bidding_dark_help_label",
            "bidding_ratio_help_label",
            "bidding_probability_help_label",
            "bidding_raise_help_label",
        )
        for name in old_names:
            with self.subTest(old_object=name):
                self.assertIsNone(page.findChild(QWidget, name))
        for round_no in range(1, 6):
            for suffix in (
                "mode_help_label",
                "primary_help_label",
                "fallback_help_label",
                "combinator_help_label",
                "primary_summary_label",
                "fallback_summary_label",
            ):
                name = f"r{round_no}_{suffix}"
                with self.subTest(old_object=name):
                    self.assertIsNone(page.findChild(QWidget, name))

        texts: list[str] = [
            label.text()
            for label in page.findChildren(QLabel)
            if label.isVisible() and label.text().strip()
        ]
        texts.extend(
            checkbox.text()
            for checkbox in page.findChildren(QCheckBox)
            if checkbox.isVisible() and checkbox.text().strip()
        )
        visible_copy: str = "\n".join(texts)
        for forbidden in (
            "帮助",
            "口径",
            "build_run_config",
            "高级参数",
            "天黑了",
            "快照",
            "模型参数与版本",
            "provenance",
            "single_linear",
        ):
            with self.subTest(forbidden=forbidden):
                haystack = visible_copy.lower() if forbidden == "provenance" else visible_copy
                self.assertNotIn(forbidden, haystack)

        # 用户点名保留的短模型介绍与短状态标签（不是旧长帮助）。
        for allowed in (
            _EXPECTED_VALUATION_DESCRIPTION,
            _EXPECTED_BIDDING_DESCRIPTION,
            "启用路人逃跑判定",
            "R6 不使用道具",
            "0 = 不设限",
            "确认游戏安全，清除上次未完成动作（仅本次）",
            "最多连续局数（0 = 不设限）",
        ):
            with self.subTest(allowed_copy=allowed):
                self.assertIn(allowed, visible_copy)
        self.assertNotIn("启用举报逃跑判定", visible_copy)
        # 条件规则提示仅在条件区展开时可见；结构保留且不是旧帮助标签。
        for round_no in range(1, 6):
            with self.subTest(condition_rule_hint=round_no):
                self.assertIsNotNone(
                    page.findChild(QLabel, f"r{round_no}_condition_rule_label")
                )

        up: QPushButton = self._primary_up(_LARGE_APPRAISAL, 1)
        down: QPushButton = self._primary_down(_LARGE_APPRAISAL, 1)
        self.assertEqual(up.text(), "↑")
        self.assertEqual(down.text(), "↓")
        # tooltip 白名单：仅 ↑/↓ 顺序按钮与 26 个 HelpIcon；其他 Auto 控件为空。
        expected_help: dict[str, str] = _expected_help_tooltips()
        tips: list[tuple[QWidget, str]] = [
            (widget, widget.toolTip())
            for widget in page.findChildren(QWidget)
            if widget.toolTip()
        ]
        self.assertTrue(tips, "应保留顺序按钮与帮助图标的短 tooltip")
        seen_help: set[str] = set()
        for widget, tip in tips:
            if isinstance(widget, HelpIcon):
                name = widget.objectName()
                seen_help.add(name)
                self.assertIn(name, expected_help)
                self.assertEqual(tip, expected_help[name])
                continue
            self.assertIsInstance(widget, QPushButton)
            name = widget.objectName()
            self.assertTrue(
                "_primary_up_" in name
                or "_primary_down_" in name
                or "_fallback_up_" in name
                or "_fallback_down_" in name,
                name,
            )
            self.assertIn(tip, ("上移", "下移"))
        self.assertEqual(seen_help, set(expected_help))
        self.assertEqual(up.toolTip(), "上移")
        self.assertEqual(down.toolTip(), "下移")

    def test_collapsible_section_toggle_keeps_values_and_is_keyboard_focusable(self) -> None:
        self._show_page()
        page: AutoAuctionPage = self.page
        section: CollapsibleSection = page.sections["budget"]
        toggle: QToolButton = self._child(QToolButton, "section_budget_toggle")
        self.assertTrue(toggle.isCheckable())
        self.assertNotEqual(toggle.focusPolicy(), Qt.FocusPolicy.NoFocus)
        self.assertTrue(section.is_expanded())
        self.assertTrue(section.content.isVisible())
        page.budget_ratio_spin.setValue(12.5)
        page.budget_offset_spin.setValue(-4321)

        toggle.click()
        self._pump(4)
        self.assertFalse(section.is_expanded())
        self.assertTrue(section.content.isHidden())
        self.assertFalse(page.budget_ratio_spin.isVisible())
        # 收起后仍按控件值收集，不丢配置。
        self._select_role()
        draft: RunConfigDraft = self._draft()
        self.assertEqual(draft.budget_ratio_percent, 12.5)
        self.assertEqual(draft.budget_offset, -4321)
        self._build()

        # 键盘（空格）展开，值仍在且可编辑。
        toggle.setFocus()
        self._pump(2)
        QTest.keyClick(toggle, Qt.Key.Key_Space)
        self._pump(4)
        self.assertTrue(section.is_expanded())
        self.assertTrue(section.content.isVisible())
        self.assertTrue(page.budget_ratio_spin.isVisible())
        self.assertEqual(page.budget_ratio_spin.value(), 12.5)
        self.assertEqual(page.budget_offset_spin.value(), -4321)


# ============================================================================
# collect_draft → build_run_config 映射
# ============================================================================
class AutoDraftMappingTests(AutoPageTestBase):
    def test_role_placeholder_raises_auto_form_error(self) -> None:
        self.assertEqual(self.page.assistant_combo.currentIndex(), 0)
        with self.assertRaises(AutoFormError) as caught:
            self.page.collect_draft()
        self.assertIsInstance(caught.exception, ValueError)
        message: str = str(caught.exception)
        self.assertIn("请先选择角色", message)
        self.assertNotIn("不会自动切换", message)
        # 抛错不改任何控件/不清空错误区。
        self.assertEqual(self.page.assistant_combo.currentIndex(), 0)
        self.assertEqual(self.page.status_label.text(), "待机")
        self.assertEqual(self.page.error_label.text(), "")
        # 选一个有效角色后即可收集并构建。
        self._select_role()
        self._build()

    def test_default_draft_builds_and_maps_zero_budgets_and_none_policies(self) -> None:
        self._select_role()
        draft: RunConfigDraft = self._draft()
        self.assertIsInstance(draft, RunConfigDraft)
        self.assertEqual(draft.venue, Venue.SEA_SHELL)
        self.assertEqual(draft.assistant, AssistantRole.ADLER)
        self.assertEqual(draft.instrument_group, _GROUP)
        self.assertEqual(draft.valuation_model_id, self.catalog.valuation_models[0].model_id)
        self.assertEqual(draft.valuation_config, "standard")
        self.assertEqual(draft.bidding_model_id, self.catalog.bidding_models[0].model_id)
        self.assertEqual(draft.budget_ratio_percent, 0.0)
        self.assertIsInstance(draft.budget_ratio_percent, float)
        self.assertEqual(draft.budget_offset, 0)
        self.assertEqual(draft.exit_strategy, ExitStrategy.NEVER)
        self.assertEqual(draft.round_exit_thresholds, (0, 0, 0, 0, 0, 0))
        self.assertFalse(draft.report_check_enabled)
        self.assertEqual(draft.max_games, 1)
        self.assertEqual(draft.required_min_assets, 0)
        self.assertEqual(
            draft.round_instrument_policies, (no_instrument(),) * 6
        )
        # 六项特别预算恒为目录顺序的 6 条（0 也传）；builder 才只保留非零。
        self.assertEqual(
            draft.special_item_budgets,
            tuple(
                SpecialItemBudget(item_id=item.item_id, amount=0)
                for item in self.page.special_budget_items
            ),
        )
        self.assertEqual(
            [entry.item_id for entry in draft.special_item_budgets],
            [4, 7, 1, 2, 3, 5],
        )
        built: BuiltRun = build_run_config(draft, catalog=self.catalog)
        config: RunConfig = built.config
        self.assertEqual(config.venue, Venue.SEA_SHELL)
        self.assertEqual(config.assistant, AssistantRole.ADLER)
        self.assertEqual(config.instrument_group, _GROUP)
        self.assertEqual(config.budget_rule.budget_ratio, 0.0)
        self.assertEqual(config.budget_rule.budget_offset, 0)
        self.assertEqual(dict(config.budget_rule.special_item_budget_adjustments), {})
        self.assertEqual(config.exit_strategy, ExitStrategy.NEVER)
        self.assertEqual(config.round_exit_thresholds, (0,) * 6)
        self.assertFalse(config.report_check_enabled)
        self.assertEqual(config.max_games, 1)
        self.assertEqual(config.required_min_assets, 0)
        self.assertEqual(len(config.round_instrument_policies), 6)
        self.assertTrue(
            all(
                policy == no_instrument()
                for policy in config.round_instrument_policies
            )
        )
        self.assertEqual(config.provenance.valuation_model.config_name, "standard")
        self.assertEqual(
            build_bidding_settings(draft.bidding_settings),
            self.catalog.bidding_models[0].default_settings,
        )

    def test_modified_basic_fields_map_to_built_config(self) -> None:
        page: AutoAuctionPage = self.page
        page.venue_combo.setCurrentIndex(page.venue_combo.findText(Venue.CORAL.value))
        self._select_role(AssistantRole.HEIYU)
        self._select_group(InstrumentGroup.APPRAISAL_ADVANCED)
        valuation: ValuationModelInfo = self.catalog.valuation_models[0]
        conservative: ValuationConfigOption = self.catalog.valuation_config(valuation.model_id, "conservative")
        page.valuation_config_combo.setCurrentIndex(
            page.valuation_config_combo.findText(conservative.display_name)
        )
        page.budget_ratio_spin.setValue(12.5)
        page.budget_offset_spin.setValue(-12_345)
        draft: RunConfigDraft = self._draft()
        built: BuiltRun = self._build()
        config: RunConfig = built.config
        self.assertEqual(config.venue, Venue.CORAL)
        self.assertEqual(config.assistant, AssistantRole.HEIYU)
        self.assertEqual(config.instrument_group, InstrumentGroup.APPRAISAL_ADVANCED)
        self.assertEqual(config.valuation_model_id, valuation.model_id)
        self.assertEqual(config.valuation_config, "conservative")
        self.assertEqual(config.bidding_model_id, self.catalog.bidding_models[0].model_id)
        self.assertEqual(config.budget_rule.budget_ratio, 0.125)
        self.assertEqual(config.budget_rule.budget_offset, -12_345)
        self.assertEqual(int(draft.budget_offset), -12_345)
        self.assertEqual(built.assembly.provenance.valuation_model.config_name, "conservative")

    def test_budget_ratio_percent_to_budget_ratio_mapping(self) -> None:
        self._select_role()
        cases: tuple[tuple[float, float], ...] = (
            (-50.0, -0.5),
            (50.0, 0.5),
            (0.0, 0.0),
            (12.5, 0.125),
            (-33.33, -0.3333),
            (0.01, 0.0001),
        )
        for percent, expected_ratio in cases:
            with self.subTest(percent=percent):
                self.page.budget_ratio_spin.setValue(percent)
                self.assertEqual(self.page.budget_ratio_spin.value(), percent)
                draft: RunConfigDraft = self._draft()
                self.assertEqual(draft.budget_ratio_percent, percent)
                self.assertIsInstance(draft.budget_ratio_percent, float)
                built: BuiltRun = build_run_config(draft, catalog=self.catalog)
                self.assertAlmostEqual(
                    built.config.budget_rule.budget_ratio, expected_ratio, places=12
                )
        self.assertEqual(self._draft().budget_ratio_percent, 0.01)

    def test_special_budgets_map_zeros_omitted_nonzero_and_maximum(self) -> None:
        self._select_role()
        self.page.special_budget_spins[4].setValue(30_000_000)
        self.page.special_budget_spins[7].setValue(3_000_000)
        self.page.special_budget_spins[2].setValue(12_345)
        draft: RunConfigDraft = self._draft()
        self.assertEqual(
            [(entry.item_id, entry.amount) for entry in draft.special_item_budgets],
            [(4, 30_000_000), (7, 3_000_000), (1, 0), (2, 12_345), (3, 0), (5, 0)],
        )
        built: BuiltRun = build_run_config(draft, catalog=self.catalog)
        self.assertEqual(
            dict(built.config.budget_rule.special_item_budget_adjustments),
            {4: 30_000_000, 7: 3_000_000, 2: 12_345},
        )
        # 0 的条目绝不出现在 BudgetRule 中；最大值可用。
        self.assertNotIn(1, built.config.budget_rule.special_item_budget_adjustments)
        self.assertNotIn(3, built.config.budget_rule.special_item_budget_adjustments)
        self.assertNotIn(5, built.config.budget_rule.special_item_budget_adjustments)
        for item in self.page.special_budget_items:
            self.page.special_budget_spins[item.item_id].setValue(item.maximum)
        draft = self._draft()
        self.assertEqual(
            [entry.amount for entry in draft.special_item_budgets],
            [item.maximum for item in self.page.special_budget_items],
        )
        built = build_run_config(draft, catalog=self.catalog)
        self.assertEqual(
            dict(built.config.budget_rule.special_item_budget_adjustments),
            {item.item_id: item.maximum for item in self.page.special_budget_items},
        )

    def test_crafted_invalid_bidding_settings_get_field_messages_from_builder(self) -> None:
        self._select_role()
        valid: RunConfigDraft = self._draft()
        base: BiddingSettingsDraft = valid.bidding_settings
        cases: tuple[tuple[BiddingSettingsDraft, str, str], ...] = (
            (
                dataclasses.replace(base, first_raise_ratio=-0.1),
                "first_raise_ratio",
                "非负",
            ),
            (
                dataclasses.replace(base, exit_unknown_ratio=1.5),
                "exit_unknown_ratio",
                "0~1",
            ),
            (
                dataclasses.replace(
                    base, opening_h_probabilities=(0.0, 0.5, 0.5)
                ),
                "opening_h_probabilities",
                "(0, 1]",
            ),
            (
                dataclasses.replace(
                    base, dark_bid_percentages=(55, 65, 80, 95, 100)
                ),
                "dark_bid_percentages",
                "6 个整数",
            ),
            (
                dataclasses.replace(
                    base, opponent_scenario_probabilities=(0.2, 0.2, 0.2)
                ),
                "opponent_scenario_probabilities",
                "之和必须为 1",
            ),
        )
        for settings, field_name, keyword in cases:
            with self.subTest(field=field_name):
                bad_draft: RunConfigDraft = dataclasses.replace(
                    valid, bidding_settings=settings
                )
                with self.assertRaises(ConfigBuildError) as caught:
                    build_run_config(bad_draft, catalog=self.catalog)
                self.assertIn(field_name, self._error_fields(caught.exception))
                self.assertIn(keyword, str(caught.exception))

    def test_collect_is_repeatable_and_does_not_mutate_controls(self) -> None:
        page: AutoAuctionPage = self.page
        self._select_role()
        p1: RoundPolicyPanel = self._panel(1)
        p1.primary_list.set_checked_ids([_GOLD_TOTAL, _LARGE_APPRAISAL])
        self._select_mode(InstrumentPolicyMode.CONDITIONAL, 1)
        p1.fallback_list.set_checked_ids([_GOLD_CELLS])
        self._enable_condition(1, 1, ConditionKind.TOTAL_CELLS_ABOVE, threshold=30)
        page.budget_ratio_spin.setValue(7.25)
        page.budget_offset_spin.setValue(-4321)
        page.special_budget_spins[4].setValue(1234567)
        page.max_games_spin.setValue(3)
        page.report_check_checkbox.setChecked(True)
        self._select_exit(ExitStrategy.THRESHOLD_PER_ROUND)
        page.exit_threshold_spins[0].setValue(1_000_000)
        before_values: tuple[str, ...] = self._control_fingerprint()
        first: RunConfigDraft = self._draft()
        second: RunConfigDraft = self._draft()
        self.assertEqual(first, second)
        self.assertEqual(
            first.bidding_settings,
            BiddingSettingsDraft.from_settings(
                self.catalog.bidding_models[0].default_settings
            ),
        )
        after_values: tuple[str, ...] = self._control_fingerprint()
        self.assertEqual(before_values, after_values)
        self.assertEqual(page.exit_strategy_combo.currentIndex(), 2)
        self.assertEqual(first.round_exit_thresholds, (1_000_000, 0, 0, 0, 0, 0))
        built: BuiltRun = build_run_config(first, catalog=self.catalog)
        self.assertEqual(built.config.max_games, 3)
        self.assertEqual(built.config.round_exit_thresholds, first.round_exit_thresholds)

    def _control_fingerprint(self) -> tuple[str, ...]:
        """收集前后控件值指纹（字符串化，避免混合值类型容器）。"""
        page: AutoAuctionPage = self.page
        p1: RoundPolicyPanel = self._panel(1)
        values: tuple[str, ...] = (
            str(page.budget_ratio_spin.value()),
            str(page.budget_offset_spin.value()),
            str(page.special_budget_spins[4].value()),
            str(page.max_games_spin.value()),
            str(p1.mode_combo.currentIndex()),
            str(p1.primary_list.checked_ids()),
            str(p1.fallback_list.checked_ids()),
            str(p1.condition_rows[0].enable_check.isChecked()),
            str(p1.condition_rows[0].cells_threshold_spin.value()),
            str(page.report_check_checkbox.isChecked()),
            str(page.exit_strategy_combo.currentIndex()),
            str(tuple(spin.value() for spin in page.exit_threshold_spins)),
            str(page.assistant_combo.currentIndex()),
        )
        return values

    def test_public_budget_is_separate_from_private_bidding_settings(self) -> None:
        page: AutoAuctionPage = self.page
        field_names: tuple[str, ...] = tuple(
            field.name for field in dataclasses.fields(BiddingSettingsDraft)
        )
        self.assertEqual(field_names, _BIDDING_SETTINGS_FIELD_NAMES)
        self.assertTrue(all("budget" not in name for name in field_names))
        self.assertNotIn("budget_rule", field_names)
        self.assertNotIn("bidding_advanced", page.sections)
        self.assertIsNotNone(page.findChild(QWidget, "budget_ratio_spin"))
        self.assertIsNotNone(page.findChild(QWidget, "budget_offset_spin"))
        for item in page.special_budget_items:
            self.assertIsNotNone(
                page.findChild(QWidget, f"special_budget_{item.item_id}_spin")
            )

        self._select_role()
        page.budget_ratio_spin.setValue(5.0)
        page.budget_offset_spin.setValue(12_345)
        page.special_budget_spins[4].setValue(500_000)
        draft: RunConfigDraft = self._draft()
        self.assertEqual(draft.budget_ratio_percent, 5.0)
        self.assertEqual(draft.budget_offset, 12_345)
        self.assertEqual(
            [(entry.item_id, entry.amount) for entry in draft.special_item_budgets][0],
            (4, 500_000),
        )
        for private_name in ("budget_ratio", "budget_offset", "special_item_budgets"):
            with self.subTest(private_name=private_name):
                self.assertFalse(hasattr(draft.bidding_settings, private_name))
        built: BuiltRun = self._build()
        self.assertEqual(built.config.budget_rule.budget_ratio, 0.05)
        self.assertEqual(built.config.budget_rule.budget_offset, 12_345)
        self.assertEqual(
            dict(built.config.budget_rule.special_item_budget_adjustments)[4],
            500_000,
        )

    def test_model_and_config_selection_updates_descriptions_and_draft(self) -> None:
        valuation: ValuationModelInfo = self.catalog.valuation_models[0]
        bidding: BiddingModelInfo = self.catalog.bidding_models[0]
        alt_configs: tuple[ValuationConfigOption, ...] = (
            dataclasses.replace(
                valuation.configs[1],
                name="beta_default",
                display_name="Beta 默认",
                is_default=True,
            ),
            dataclasses.replace(
                valuation.configs[0],
                name="beta_alt",
                display_name="Beta 备选",
                is_default=False,
            ),
        )
        alt_valuation: ValuationModelInfo = dataclasses.replace(
            valuation,
            model_id="valuation_beta",
            display_name="备用估价模型",
            description="备用估价说明：按均值与道具信息估算。",
            configs=alt_configs,
        )
        base_settings: SimpleLinearSettings = self.catalog.bidding_models[0].default_settings
        alt_settings: SimpleLinearSettings = dataclasses.replace(
            base_settings, exit_small_grid_max=222, trend_weight=0.375
        )
        alt_bidding: BiddingModelInfo = dataclasses.replace(
            bidding,
            model_id="bidding_beta",
            display_name="备用出价模型",
            description="备用出价说明：按自身估价与预算出价。",
            default_settings=alt_settings,
        )
        custom_catalog: ModelCatalog = dataclasses.replace(
            self.catalog,
            valuation_models=(valuation, alt_valuation),
            bidding_models=(bidding, alt_bidding),
        )
        page = AutoAuctionPage(custom_catalog)
        try:
            page.assistant_combo.setCurrentIndex(
                page.assistant_combo.findText(AssistantRole.ADLER.value)
            )
            # 初始说明来自当前目录模型。
            self.assertEqual(
                page.valuation_description_label.text(), valuation.description
            )
            self.assertEqual(
                page.bidding_description_label.text(), bidding.description
            )

            # 估价模型切换：配置档选项与默认档随目录刷新。
            page.valuation_model_combo.setCurrentIndex(1)
            self._pump(3)
            self.assertEqual(page.valuation_model_combo.currentText(), "备用估价模型")
            self.assertEqual(
                page.valuation_description_label.text(),
                "备用估价说明：按均值与道具信息估算。",
            )
            self.assertNotEqual(
                page.valuation_description_label.text(), valuation.description
            )
            self.assertEqual(
                [page.valuation_config_combo.itemText(i) for i in range(page.valuation_config_combo.count())],
                ["Beta 默认", "Beta 备选"],
            )
            self.assertEqual(page.valuation_config_combo.currentText(), "Beta 默认")
            page.valuation_config_combo.setCurrentIndex(1)
            draft: RunConfigDraft = page.collect_draft()
            self.assertEqual(draft.valuation_model_id, "valuation_beta")
            self.assertEqual(draft.valuation_config, "beta_alt")

            # 切回原模型：配置档列表与默认档恢复为原目录项。
            page.valuation_model_combo.setCurrentIndex(0)
            self._pump(3)
            self.assertEqual(
                page.valuation_description_label.text(), valuation.description
            )
            self.assertEqual(
                [page.valuation_config_combo.itemText(i) for i in range(page.valuation_config_combo.count())],
                [option.display_name for option in valuation.configs],
            )
            default_option = custom_catalog.valuation_config(
                valuation.model_id, valuation.default_config_name
            )
            self.assertEqual(page.valuation_config_combo.currentText(), default_option.display_name)
            aggressive = custom_catalog.valuation_config(valuation.model_id, "aggressive")
            page.valuation_config_combo.setCurrentIndex(
                page.valuation_config_combo.findText(aggressive.display_name)
            )
            draft = page.collect_draft()
            self.assertEqual(draft.valuation_model_id, valuation.model_id)
            self.assertEqual(draft.valuation_config, "aggressive")

            # 出价模型切换：id 与默认私有参数都随所选目录项进入 draft。
            page.bidding_model_combo.setCurrentIndex(1)
            self._pump(2)
            self.assertEqual(
                page.bidding_description_label.text(),
                "备用出价说明：按自身估价与预算出价。",
            )
            self.assertNotEqual(
                page.bidding_description_label.text(), bidding.description
            )
            draft = page.collect_draft()
            self.assertEqual(draft.bidding_model_id, "bidding_beta")
            self.assertEqual(
                draft.bidding_settings,
                BiddingSettingsDraft.from_settings(alt_settings),
            )
            page.bidding_model_combo.setCurrentIndex(0)
            self._pump(2)
            self.assertEqual(
                page.bidding_description_label.text(), bidding.description
            )
            draft = page.collect_draft()
            self.assertEqual(draft.bidding_model_id, bidding.model_id)
            self.assertEqual(
                draft.bidding_settings,
                BiddingSettingsDraft.from_settings(base_settings),
            )
            built: BuiltRun = build_run_config(draft, catalog=self.catalog)
            self.assertEqual(
                build_bidding_settings(draft.bidding_settings), base_settings
            )
            self.assertIsNotNone(built.assembly.bidding_snapshot)
        finally:
            page.close()
            page.deleteLater()
            self._pump(3)

    def test_exit_strategy_threshold_visibility_and_mapping(self) -> None:
        page: AutoAuctionPage = self.page
        self._select_role()
        combo: QComboBox = page.exit_strategy_combo
        container: QWidget = page.exit_threshold_container
        self.assertEqual(combo.currentText(), "始终不退出")
        self.assertTrue(container.isHidden())
        self.assertFalse(container.isEnabled())
        # 非阈值策略：即使隐藏的阈值控件被程序性改了值，也不带入草稿。
        for spin in page.exit_threshold_spins:
            spin.setValue(1_234_567)
        draft: RunConfigDraft = self._draft()
        self.assertEqual(draft.exit_strategy, ExitStrategy.NEVER)
        self.assertEqual(draft.round_exit_thresholds, (0, 0, 0, 0, 0, 0))
        self._select_exit(ExitStrategy.MODEL_SUGGESTION)
        draft = self._draft()
        self.assertEqual(draft.exit_strategy, ExitStrategy.MODEL_SUGGESTION)
        self.assertEqual(draft.round_exit_thresholds, (0, 0, 0, 0, 0, 0))
        self.assertTrue(container.isHidden())
        built: BuiltRun = build_run_config(draft, catalog=self.catalog)
        self.assertEqual(built.config.exit_strategy, ExitStrategy.MODEL_SUGGESTION)
        self.assertEqual(built.config.round_exit_thresholds, (0,) * 6)
        # THRESHOLD 才显示并启用六个阈值。
        self._select_exit(ExitStrategy.THRESHOLD_PER_ROUND)
        self.assertFalse(container.isHidden())
        self.assertTrue(container.isEnabled())
        for spin in page.exit_threshold_spins:
            self.assertTrue(spin.isEnabled())
        thresholds: tuple[int, ...] = (
            1_000_000, 0, 2_000_000, 3_000_000, 4_000_000, 50_000_000
        )
        for spin, value in zip(page.exit_threshold_spins, thresholds, strict=True):
            spin.setValue(value)
        draft = self._draft()
        self.assertEqual(draft.exit_strategy, ExitStrategy.THRESHOLD_PER_ROUND)
        self.assertEqual(draft.round_exit_thresholds, thresholds)
        built = build_run_config(draft, catalog=self.catalog)
        self.assertEqual(built.config.exit_strategy, ExitStrategy.THRESHOLD_PER_ROUND)
        self.assertEqual(built.config.round_exit_thresholds, thresholds)
        # 切回 NEVER：隐藏并禁用，收集为全 0（不带隐藏值）。
        self._select_exit(ExitStrategy.NEVER)
        self.assertTrue(container.isHidden())
        self.assertFalse(container.isEnabled())
        self.assertEqual(
            self._draft().round_exit_thresholds, (0, 0, 0, 0, 0, 0)
        )

    def test_report_check_default_off_and_maps_to_config(self) -> None:
        self._select_role()
        self.assertFalse(self.page.report_check_checkbox.isChecked())
        self.assertFalse(self._draft().report_check_enabled)
        self.assertFalse(self._build().config.report_check_enabled)
        self.page.report_check_checkbox.setChecked(True)
        self.assertTrue(self._draft().report_check_enabled)
        self.assertTrue(self._build().config.report_check_enabled)
        self.page.report_check_checkbox.setChecked(False)
        self.assertFalse(self._draft().report_check_enabled)
        self.assertFalse(self._build().config.report_check_enabled)

    def test_pending_clear_flag_defaults_clears_and_is_isolated(self) -> None:
        page: AutoAuctionPage = self.page
        checkbox: QCheckBox = page.pending_clear_checkbox
        self.assertEqual(checkbox.objectName(), "auto_pending_clear_checkbox")
        self.assertFalse(checkbox.isChecked())
        self.assertFalse(page.pending_clear_confirmed())
        self._select_role()
        page.budget_ratio_spin.setValue(5.0)
        page.report_check_checkbox.setChecked(True)
        self._panel(1).primary_list.set_checked_ids([_GOLD_TOTAL])
        before: RunConfigDraft = self._draft()
        checkbox.setChecked(True)
        self.assertTrue(page.pending_clear_confirmed())
        page.set_form_error("旧错误")
        page.clear_launch_flags()
        self.assertFalse(checkbox.isChecked())
        self.assertFalse(page.pending_clear_confirmed())
        after: RunConfigDraft = self._draft()
        self.assertEqual(before, after)
        # clear_launch_flags 不清错误、不清配置。
        self.assertEqual(page.error_label.text(), "旧错误")
        self.assertTrue(page.report_check_checkbox.isChecked())
        self.assertEqual(page.budget_ratio_spin.value(), 5.0)
        # 运行锁定期间也可清空一次性确认；解锁后复选框恢复可用。
        checkbox.setChecked(True)
        page.set_running_state(True)
        self.assertFalse(checkbox.isEnabled())
        page.clear_launch_flags()
        self.assertFalse(page.pending_clear_confirmed())
        page.set_running_state(False)
        self.assertTrue(checkbox.isEnabled())
        self.assertFalse(page.pending_clear_confirmed())

    def test_full_configuration_round_trip(self) -> None:
        page: AutoAuctionPage = self.page
        page.venue_combo.setCurrentIndex(page.venue_combo.findText(Venue.PEARL.value))
        self._select_role(AssistantRole.JIUYUAN)
        self._select_group(InstrumentGroup.SUPER_APPRAISAL)
        valuation: ValuationModelInfo = self.catalog.valuation_models[0]
        conservative: ValuationConfigOption = self.catalog.valuation_config(valuation.model_id, "conservative")
        page.valuation_config_combo.setCurrentIndex(
            page.valuation_config_combo.findText(conservative.display_name)
        )
        page.budget_ratio_spin.setValue(-12.5)
        page.budget_offset_spin.setValue(250_000)
        special_amounts: dict[int, int] = {
            4: 30_000_000, 7: 3_000_000, 1: 10_000_000, 2: 0, 3: 5_000_000, 5: 0
        }
        for item_id, amount in special_amounts.items():
            page.special_budget_spins[item_id].setValue(amount)

        group: InstrumentGroup = InstrumentGroup.SUPER_APPRAISAL
        instruments: tuple[InstrumentId, ...] = group.instruments
        self.assertIn(InstrumentId.GOLD_COUNT, instruments)
        self.assertIn(InstrumentId.SUPER_APPRAISAL, instruments)
        self.assertIn(InstrumentId.SUPER_SIZE, instruments)
        self.assertIn(InstrumentId.SPECIAL_IDENTIFY, instruments)

        # R1 DIRECT：按点击顺序选择。
        self._primary_check(InstrumentId.GOLD_COUNT, 1).click()
        self._primary_check(InstrumentId.SPECIAL_IDENTIFY, 1).click()
        self.assertEqual(self._panel(1).mode_combo.currentText(), "直接使用")

        # R2 CONDITIONAL + 品质多选 + 总格数阈值，ANY。
        self._panel(2).primary_list.set_checked_ids([InstrumentId.SUPER_APPRAISAL])
        self._select_mode(InstrumentPolicyMode.CONDITIONAL, 2)
        self._panel(2).fallback_list.set_checked_ids([InstrumentId.SUPER_SIZE])
        self._panel(2).combinator_combo.setCurrentIndex(
            self._panel(2).combinator_combo.findText("任一满足")
        )
        self._enable_condition(
            2, 1, ConditionKind.QUALITY_EXISTS,
            qualities=(Quality.GOLD, Quality.RED),
        )
        self._enable_condition(2, 2, ConditionKind.TOTAL_CELLS_ABOVE, threshold=100)

        # R3 仅候补 + 箱子类型条件，ALL。
        self._panel(3).fallback_list.set_checked_ids([InstrumentId.SUPER_SIZE])
        self._enable_condition(3, 1, ConditionKind.BOX_IS, box=BoxType.PEARL_BRIGHT)

        # R4 不使用道具（默认）。
        self.assertEqual(self._panel(4).mode_combo.currentText(), "不使用")

        # R5 CONDITIONAL：buff + 轮廓多选，ALL；第 3 行保持未启用。
        self._panel(5).primary_list.set_checked_ids([InstrumentId.SUPER_SIZE])
        self._select_mode(InstrumentPolicyMode.CONDITIONAL, 5)
        self._panel(5).fallback_list.set_checked_ids([InstrumentId.GOLD_COUNT])
        self._enable_condition(5, 1, ConditionKind.BUFF_IS, buff=FieldBuff.DARK)
        self._enable_condition(
            5, 2, ConditionKind.SHAPE_EXISTS,
            shapes=(GridShape(1, 1), GridShape(5, 5)),
        )

        self._select_exit(ExitStrategy.THRESHOLD_PER_ROUND)
        thresholds: tuple[int, ...] = (
            1_000_000, 0, 2_000_000, 0, 5_000_000, 10_000_000
        )
        for spin, value in zip(page.exit_threshold_spins, thresholds, strict=True):
            spin.setValue(value)
        page.report_check_checkbox.setChecked(True)
        page.pending_clear_checkbox.setChecked(True)

        draft: RunConfigDraft = self._draft()
        self.assertEqual(draft.venue, Venue.PEARL)
        self.assertEqual(draft.assistant, AssistantRole.JIUYUAN)
        self.assertEqual(draft.instrument_group, group)
        self.assertEqual(draft.valuation_config, "conservative")
        self.assertEqual(draft.budget_ratio_percent, -12.5)
        self.assertEqual(draft.budget_offset, 250_000)
        self.assertEqual(draft.exit_strategy, ExitStrategy.THRESHOLD_PER_ROUND)
        self.assertEqual(draft.round_exit_thresholds, thresholds)
        self.assertTrue(draft.report_check_enabled)
        self.assertEqual(draft.max_games, 1)
        self.assertEqual(draft.required_min_assets, 0)

        expected_policies: tuple[InstrumentPolicy, ...] = (
            InstrumentPolicy(
                mode=InstrumentPolicyMode.DIRECT,
                primary_order=(InstrumentId.GOLD_COUNT, InstrumentId.SPECIAL_IDENTIFY),
            ),
            InstrumentPolicy(
                mode=InstrumentPolicyMode.CONDITIONAL,
                primary_order=(InstrumentId.SUPER_APPRAISAL,),
                fallback_order=(InstrumentId.SUPER_SIZE,),
                conditions=(
                    ConditionRule(
                        kind=ConditionKind.QUALITY_EXISTS,
                        enabled=True,
                        qualities=(Quality.GOLD, Quality.RED),
                    ),
                    ConditionRule(
                        kind=ConditionKind.TOTAL_CELLS_ABOVE,
                        enabled=True,
                        threshold=100,
                    ),
                ),
                combinator=ConditionCombinator.ANY,
            ),
            InstrumentPolicy(
                mode=InstrumentPolicyMode.CONDITIONAL,
                fallback_order=(InstrumentId.SUPER_SIZE,),
                conditions=(
                    ConditionRule(
                        kind=ConditionKind.BOX_IS,
                        enabled=True,
                        box=BoxType.PEARL_BRIGHT,
                    ),
                ),
                combinator=ConditionCombinator.ALL,
            ),
            no_instrument(),
            InstrumentPolicy(
                mode=InstrumentPolicyMode.CONDITIONAL,
                primary_order=(InstrumentId.SUPER_SIZE,),
                fallback_order=(InstrumentId.GOLD_COUNT,),
                conditions=(
                    ConditionRule(
                        kind=ConditionKind.BUFF_IS,
                        enabled=True,
                        buff=FieldBuff.DARK,
                    ),
                    ConditionRule(
                        kind=ConditionKind.SHAPE_EXISTS,
                        enabled=True,
                        shapes=(GridShape(1, 1), GridShape(5, 5)),
                    ),
                ),
                combinator=ConditionCombinator.ALL,
            ),
            no_instrument(),
        )
        self.assertEqual(draft.round_instrument_policies, expected_policies)
        self.assertTrue(page.pending_clear_confirmed())

        built: BuiltRun = build_run_config(draft, catalog=self.catalog)
        config: RunConfig = built.config
        self.assertEqual(config.venue, Venue.PEARL)
        self.assertEqual(config.assistant, AssistantRole.JIUYUAN)
        self.assertEqual(config.instrument_group, group)
        self.assertEqual(config.valuation_model_id, valuation.model_id)
        self.assertEqual(config.valuation_config, "conservative")
        self.assertEqual(config.bidding_model_id, self.catalog.bidding_models[0].model_id)
        self.assertEqual(config.round_instrument_policies, expected_policies)
        self.assertEqual(config.round_instrument_policies[5], no_instrument())
        self.assertEqual(config.exit_strategy, ExitStrategy.THRESHOLD_PER_ROUND)
        self.assertEqual(config.round_exit_thresholds, thresholds)
        self.assertTrue(config.report_check_enabled)
        self.assertEqual(config.max_games, 1)
        self.assertEqual(config.required_min_assets, 0)
        self.assertAlmostEqual(config.budget_rule.budget_ratio, -0.125, places=12)
        self.assertEqual(config.budget_rule.budget_offset, 250_000)
        self.assertEqual(
            dict(config.budget_rule.special_item_budget_adjustments),
            {4: 30_000_000, 7: 3_000_000, 1: 10_000_000, 3: 5_000_000},
        )
        self.assertEqual(built.assembly.provenance.valuation_model.config_name, "conservative")
        default_settings: SimpleLinearSettings = (
            self.catalog.bidding_models[0].default_settings
        )
        self.assertEqual(
            draft.bidding_settings,
            BiddingSettingsDraft.from_settings(default_settings),
        )
        self.assertEqual(
            build_bidding_settings(draft.bidding_settings),
            default_settings,
        )


# ============================================================================
# 道具策略 / 条件联动
# ============================================================================
class AutoInstrumentPolicyTests(AutoPageTestBase):
    def _select_first_primary(self, instrument: InstrumentId = _GOLD_TOTAL) -> RoundPolicyPanel:
        panel: RoundPolicyPanel = self._panel(1)
        self._primary_check(instrument, 1).click()
        return panel

    def test_no_instrument_mode_disabled_and_select_auto_switches_to_direct(self) -> None:
        page: AutoAuctionPage = self.page
        self._select_role()
        panel: RoundPolicyPanel = self._panel(1)
        self.assertEqual(panel.mode_combo.objectName(), "r1_mode_combo")
        self.assertEqual(panel.mode_combo.currentText(), "不使用")
        self.assertFalse(panel.mode_combo.isEnabled())
        self.assertTrue(panel.fallback_container.isHidden())
        self.assertTrue(panel.condition_container.isHidden())
        checkbox: QCheckBox = self._primary_check(_GOLD_TOTAL)
        self.assertTrue(checkbox.isEnabled())
        checkbox.click()
        self.assertEqual(panel.primary_list.checked_ids(), (_GOLD_TOTAL,))
        self.assertEqual(panel.mode_combo.currentText(), "直接使用")
        self.assertTrue(panel.mode_combo.isEnabled())
        self.assertTrue(panel.fallback_container.isHidden())
        self.assertTrue(panel.condition_container.isHidden())
        policy: InstrumentPolicy = self._draft().round_instrument_policies[0]
        self.assertEqual(
            policy,
            InstrumentPolicy(
                mode=InstrumentPolicyMode.DIRECT,
                primary_order=(_GOLD_TOTAL,),
            ),
        )
        self._build()
        # 取消最后一个道具 → 回到 NONE 且使用方式再次置灰。
        checkbox.click()
        self.assertEqual(panel.primary_list.checked_ids(), ())
        self.assertEqual(panel.mode_combo.currentText(), "不使用")
        self.assertFalse(panel.mode_combo.isEnabled())
        self.assertEqual(self._draft().round_instrument_policies[0], no_instrument())
        self._build()

    def test_click_order_and_recheck_appends_to_end(self) -> None:
        page: AutoAuctionPage = self.page
        self._select_role()
        panel: RoundPolicyPanel = self._panel(1)
        checks: dict[InstrumentId, QCheckBox] = {
            instrument: self._primary_check(instrument, 1)
            for instrument in _GROUP_INSTRUMENTS
        }
        for instrument in (_LARGE_SIZE, _LARGE_APPRAISAL, _GOLD_TOTAL):
            checks[instrument].click()
        expected: tuple[InstrumentId, ...] = (_LARGE_SIZE, _LARGE_APPRAISAL, _GOLD_TOTAL)
        self.assertEqual(panel.primary_list.checked_ids(), expected)
        labels: dict[InstrumentId, str] = {
            instrument: self._child(QLabel, f"r1_primary_order_{instrument.name}").text()
            for instrument in _GROUP_INSTRUMENTS
        }
        self.assertEqual(labels[_LARGE_SIZE], "1.")
        self.assertEqual(labels[_LARGE_APPRAISAL], "2.")
        self.assertEqual(labels[_GOLD_TOTAL], "3.")
        self.assertEqual(labels[_LARGE_IDENTIFY], "")
        self.assertEqual(labels[_GOLD_CELLS], "")
        policy: InstrumentPolicy = self._draft().round_instrument_policies[0]
        self.assertEqual(policy.primary_order, expected)
        self.assertIs(policy.mode, InstrumentPolicyMode.DIRECT)
        # 取消中间项：后面的顺序号前移。
        checks[_LARGE_APPRAISAL].click()
        self.assertEqual(
            panel.primary_list.checked_ids(), (_LARGE_SIZE, _GOLD_TOTAL)
        )
        self.assertEqual(
            self._child(QLabel, "r1_primary_order_LARGE_SIZE").text(), "1."
        )
        self.assertEqual(
            self._child(QLabel, "r1_primary_order_GOLD_TOTAL").text(), "2."
        )
        self.assertEqual(
            self._child(QLabel, "r1_primary_order_LARGE_APPRAISAL").text(), ""
        )
        # 重新勾选排到最后，而不是回到原位置。
        checks[_LARGE_APPRAISAL].click()
        self.assertEqual(
            panel.primary_list.checked_ids(),
            (_LARGE_SIZE, _GOLD_TOTAL, _LARGE_APPRAISAL),
        )
        self.assertEqual(
            self._child(QLabel, "r1_primary_order_LARGE_APPRAISAL").text(), "3."
        )
        self.assertEqual(
            self._draft().round_instrument_policies[0].primary_order,
            (_LARGE_SIZE, _GOLD_TOTAL, _LARGE_APPRAISAL),
        )
        # 顺序来自有序列表而非控件遍历（遍历顺序实际是枚举/组内顺序）。
        self.assertNotEqual(
            tuple(i for i in _GROUP_INSTRUMENTS if checks[i].isChecked()),
            panel.primary_list.checked_ids(),
        )

    def test_move_up_and_down_adjust_order_and_disable_at_ends(self) -> None:
        self._select_role()
        panel: RoundPolicyPanel = self._panel(1)
        for instrument in (_GOLD_TOTAL, _GOLD_CELLS, _LARGE_APPRAISAL):
            self._primary_check(instrument, 1).click()
        self.assertEqual(
            panel.primary_list.checked_ids(), (_GOLD_TOTAL, _GOLD_CELLS, _LARGE_APPRAISAL)
        )
        self.assertFalse(self._primary_up(_GOLD_TOTAL, 1).isEnabled())
        self.assertFalse(self._primary_down(_LARGE_APPRAISAL, 1).isEnabled())
        self.assertTrue(self._primary_down(_GOLD_TOTAL, 1).isEnabled())
        self.assertTrue(self._primary_up(_GOLD_CELLS, 1).isEnabled())
        # GOLD_CELLS 上移一位 → [GOLD_CELLS, GOLD_TOTAL, LARGE_APPRAISAL]
        self._primary_up(_GOLD_CELLS, 1).click()
        self.assertEqual(
            panel.primary_list.checked_ids(), (_GOLD_CELLS, _GOLD_TOTAL, _LARGE_APPRAISAL)
        )
        self.assertEqual(
            self._child(QLabel, "r1_primary_order_GOLD_CELLS").text(), "1."
        )
        self.assertEqual(
            self._child(QLabel, "r1_primary_order_GOLD_TOTAL").text(), "2."
        )
        self.assertFalse(self._primary_up(_GOLD_CELLS, 1).isEnabled())
        # GOLD_TOTAL 下移一位 → [GOLD_CELLS, LARGE_APPRAISAL, GOLD_TOTAL]
        self._primary_down(_GOLD_TOTAL, 1).click()
        self.assertEqual(
            panel.primary_list.checked_ids(), (_GOLD_CELLS, _LARGE_APPRAISAL, _GOLD_TOTAL)
        )
        self.assertEqual(
            self._child(QLabel, "r1_primary_order_LARGE_APPRAISAL").text(), "2."
        )
        self.assertEqual(
            self._child(QLabel, "r1_primary_order_GOLD_TOTAL").text(), "3."
        )
        self.assertFalse(self._primary_down(_GOLD_TOTAL, 1).isEnabled())
        self.assertTrue(self._primary_up(_GOLD_TOTAL, 1).isEnabled())
        self.assertEqual(
            self._draft().round_instrument_policies[0].primary_order,
            (_GOLD_CELLS, _LARGE_APPRAISAL, _GOLD_TOTAL),
        )
        # 未勾选行的上移/下移按钮不可用。
        self.assertFalse(self._primary_up(_LARGE_SIZE, 1).isEnabled())
        self.assertFalse(self._primary_down(_LARGE_SIZE, 1).isEnabled())
        self._build()

    def test_ordered_list_api_validates_group_and_preserves_given_order(self) -> None:
        self._select_role()
        panel: RoundPolicyPanel = self._panel(1)
        instruments: OrderedInstrumentList = panel.primary_list
        instruments.set_checked_ids([_GOLD_CELLS, _LARGE_SIZE])
        self.assertEqual(instruments.checked_ids(), (_GOLD_CELLS, _LARGE_SIZE))
        self.assertTrue(self._primary_check(_GOLD_CELLS, 1).isChecked())
        self.assertTrue(self._primary_check(_LARGE_SIZE, 1).isChecked())
        self.assertEqual(
            self._child(QLabel, "r1_primary_order_GOLD_CELLS").text(), "1."
        )
        self.assertEqual(
            self._child(QLabel, "r1_primary_order_LARGE_SIZE").text(), "2."
        )
        self.assertEqual(
            self._draft().round_instrument_policies[0].primary_order,
            (_GOLD_CELLS, _LARGE_SIZE),
        )
        # 重复项去重（保留首次出现位置）。
        instruments.set_checked_ids([_GOLD_CELLS, _LARGE_SIZE, _GOLD_CELLS])
        self.assertEqual(instruments.checked_ids(), (_GOLD_CELLS, _LARGE_SIZE))
        # 不属于当前仪器组的道具被明确拒绝，且不改变现有选择/顺序。
        before: tuple[InstrumentId, ...] = instruments.checked_ids()
        with self.assertRaises(ValueError) as caught:
            instruments.set_checked_ids([InstrumentId.PURPLE_COUNT])
        self.assertIn("不属于当前仪器组", str(caught.exception))
        self.assertEqual(instruments.checked_ids(), before)
        self.assertEqual(instruments.available_instruments(), _GROUP_INSTRUMENTS)

    def test_conditional_shows_fallback_and_condition_area_and_combinator(self) -> None:
        self._select_role()
        panel: RoundPolicyPanel = self._panel(1)
        self._primary_check(_LARGE_APPRAISAL, 1).click()
        self._select_mode(InstrumentPolicyMode.CONDITIONAL, 1)
        self.assertEqual(panel.mode_combo.currentText(), "条件使用")
        self.assertTrue(panel.mode_combo.isEnabled())
        self.assertFalse(panel.fallback_container.isHidden())
        self.assertFalse(panel.condition_container.isHidden())
        self.assertTrue(panel.condition_container.isEnabled())
        self.assertTrue(panel.fallback_container.isEnabled())
        self.assertEqual(panel.combinator_combo.currentText(), "全部满足")
        self.assertEqual(
            [panel.combinator_combo.itemText(i) for i in range(panel.combinator_combo.count())],
            ["全部满足", "任一满足"],
        )
        # 不满足时的候补：可配置、有顺序。
        fallback_checks: dict[InstrumentId, QCheckBox] = {
            instrument: self._fallback_check(instrument, 1)
            for instrument in _GROUP_INSTRUMENTS
        }
        self.assertTrue(fallback_checks[_GOLD_TOTAL].isEnabled())
        fallback_checks[_GOLD_TOTAL].click()
        fallback_checks[_GOLD_CELLS].click()
        self.assertEqual(panel.fallback_list.checked_ids(), (_GOLD_TOTAL, _GOLD_CELLS))
        self.assertEqual(
            self._child(QLabel, "r1_fallback_order_GOLD_TOTAL").text(), "1."
        )
        self.assertEqual(
            self._child(QLabel, "r1_fallback_order_GOLD_CELLS").text(), "2."
        )
        policy: InstrumentPolicy = self._draft().round_instrument_policies[0]
        self.assertEqual(
            policy,
            InstrumentPolicy(
                mode=InstrumentPolicyMode.CONDITIONAL,
                primary_order=(_LARGE_APPRAISAL,),
                fallback_order=(_GOLD_TOTAL, _GOLD_CELLS),
                conditions=(),
                combinator=ConditionCombinator.ALL,
            ),
        )
        self._build()
        # 候补上移/下移独立于主选。
        self._child(QPushButton, "r1_fallback_up_GOLD_CELLS").click()
        self.assertEqual(
            panel.fallback_list.checked_ids(), (_GOLD_CELLS, _GOLD_TOTAL)
        )
        self.assertEqual(
            self._primary_check(_LARGE_APPRAISAL, 1).isChecked(), True
        )
        # 组合方式 ANY/ALL 精确映射。
        panel.combinator_combo.setCurrentIndex(
            panel.combinator_combo.findText("任一满足")
        )
        self.assertIs(
            self._draft().round_instrument_policies[0].combinator,
            ConditionCombinator.ANY,
        )
        self._build()
        panel.combinator_combo.setCurrentIndex(
            panel.combinator_combo.findText("全部满足")
        )
        self.assertIs(
            self._draft().round_instrument_policies[0].combinator,
            ConditionCombinator.ALL,
        )

    def test_manual_none_clears_primary_fallback_and_conditions(self) -> None:
        self._select_role()
        panel: RoundPolicyPanel = self._panel(1)
        panel.primary_list.set_checked_ids([_LARGE_APPRAISAL, _GOLD_TOTAL])
        self._select_mode(InstrumentPolicyMode.CONDITIONAL, 1)
        panel.fallback_list.set_checked_ids([_GOLD_CELLS])
        self._enable_condition(1, 1, ConditionKind.BOX_IS, box=BoxType.CORAL_GLAZED)
        self._enable_condition(1, 2, ConditionKind.TOTAL_CELLS_ABOVE, threshold=25)
        self.assertEqual(len(self._draft().round_instrument_policies[0].conditions), 2)
        # 手动切“不使用道具”：清空主选、候补与条件（含隐藏状态），模式置灰。
        self._select_mode(InstrumentPolicyMode.NONE, 1)
        self.assertEqual(panel.primary_list.checked_ids(), ())
        self.assertEqual(panel.fallback_list.checked_ids(), ())
        for instrument in _GROUP_INSTRUMENTS:
            self.assertFalse(self._primary_check(instrument, 1).isChecked())
            self.assertFalse(self._fallback_check(instrument, 1).isChecked())
            self.assertEqual(
                self._child(QLabel, f"r1_primary_order_{instrument.name}").text(), ""
            )
        self.assertEqual(panel.mode_combo.currentText(), "不使用")
        self.assertFalse(panel.mode_combo.isEnabled())
        self.assertTrue(panel.fallback_container.isHidden())
        self.assertTrue(panel.condition_container.isHidden())
        for row in panel.condition_rows:
            self.assertFalse(row.enable_check.isChecked())
            self.assertEqual(row.kind_combo.currentIndex(), 0)
            self.assertTrue(row.shape_any_check.isChecked())
            self.assertTrue(row.value_stack.isHidden())
        policy: InstrumentPolicy = self._draft().round_instrument_policies[0]
        self.assertEqual(policy, no_instrument())
        self._build()
        # 再次选择主选：自动 DIRECT，之前的条件状态不会被带入。
        self._primary_check(_GOLD_TOTAL, 1).click()
        self.assertEqual(panel.mode_combo.currentText(), "直接使用")
        policy = self._draft().round_instrument_policies[0]
        self.assertEqual(
            policy,
            InstrumentPolicy(
                mode=InstrumentPolicyMode.DIRECT, primary_order=(_GOLD_TOTAL,)
            ),
        )
        self._build()

    def test_direct_clears_and_ignores_fallback_and_conditions(self) -> None:
        self._select_role()
        panel: RoundPolicyPanel = self._panel(1)
        panel.primary_list.set_checked_ids([_LARGE_APPRAISAL])
        self._select_mode(InstrumentPolicyMode.CONDITIONAL, 1)
        panel.fallback_list.set_checked_ids([_GOLD_CELLS, _GOLD_TOTAL])
        self._enable_condition(1, 1, ConditionKind.BOX_IS, box=BoxType.CORAL_GLAZED)
        self.assertEqual(panel.fallback_list.checked_ids(), (_GOLD_CELLS, _GOLD_TOTAL))
        # 切 DIRECT：候补与条件清空并隐藏；收集只带主选。
        self._select_mode(InstrumentPolicyMode.DIRECT, 1)
        self.assertEqual(panel.mode_combo.currentText(), "直接使用")
        self.assertEqual(panel.fallback_list.checked_ids(), ())
        self.assertTrue(panel.fallback_container.isHidden())
        self.assertTrue(panel.condition_container.isHidden())
        for row in panel.condition_rows:
            self.assertFalse(row.enable_check.isChecked())
        policy: InstrumentPolicy = self._draft().round_instrument_policies[0]
        self.assertEqual(
            policy,
            InstrumentPolicy(
                mode=InstrumentPolicyMode.DIRECT,
                primary_order=(_LARGE_APPRAISAL,),
                fallback_order=(),
                conditions=(),
                combinator=ConditionCombinator.ALL,
            ),
        )
        self._build()
        # 即便程序性勾选隐藏候补，也会被清理，不会进入 DIRECT 策略。
        hidden_fallback: QCheckBox = self._fallback_check(_GOLD_TOTAL, 1)
        hidden_fallback.setChecked(True)
        self.assertEqual(panel.fallback_list.checked_ids(), ())
        # 即便程序性启用隐藏条件行，DIRECT 的 collect 也忽略条件。
        hidden_condition: ConditionRowWidget = panel.condition_rows[0]
        hidden_condition.enable_check.setChecked(True)
        policy = self._draft().round_instrument_policies[0]
        self.assertIs(policy.mode, InstrumentPolicyMode.DIRECT)
        self.assertEqual(policy.fallback_order, ())
        self.assertEqual(policy.conditions, ())
        self._build()

    def test_conditional_fallback_only_is_valid(self) -> None:
        self._select_role()
        panel: RoundPolicyPanel = self._panel(1)
        self._primary_check(_LARGE_APPRAISAL, 1).click()
        self._select_mode(InstrumentPolicyMode.CONDITIONAL, 1)
        panel.fallback_list.set_checked_ids([_GOLD_TOTAL, _GOLD_CELLS])
        # 先选主选→切条件→再取消主选但保留候补：不得强制回 NONE。
        self._primary_check(_LARGE_APPRAISAL, 1).click()
        self.assertEqual(panel.primary_list.checked_ids(), ())
        self.assertEqual(panel.fallback_list.checked_ids(), (_GOLD_TOTAL, _GOLD_CELLS))
        self.assertEqual(panel.mode_combo.currentText(), "条件使用")
        self.assertTrue(panel.mode_combo.isEnabled())
        self.assertFalse(panel.fallback_container.isHidden())
        self.assertFalse(panel.condition_container.isHidden())
        policy: InstrumentPolicy = self._draft().round_instrument_policies[0]
        self.assertEqual(
            policy,
            InstrumentPolicy(
                mode=InstrumentPolicyMode.CONDITIONAL,
                primary_order=(),
                fallback_order=(_GOLD_TOTAL, _GOLD_CELLS),
            ),
        )
        self._build()
        # 候选清空后回到 NONE、使用方式置灰、条件区隐藏。
        panel.fallback_list.clear()
        self.assertEqual(panel.mode_combo.currentText(), "不使用")
        self.assertFalse(panel.mode_combo.isEnabled())
        self.assertTrue(panel.fallback_container.isHidden())
        self.assertTrue(panel.condition_container.isHidden())
        self.assertEqual(self._draft().round_instrument_policies[0], no_instrument())

    def test_selecting_only_fallback_via_api_normalizes_to_conditional(self) -> None:
        self._select_role()
        panel: RoundPolicyPanel = self._panel(1)
        self.assertEqual(panel.mode_combo.currentText(), "不使用")
        panel.fallback_list.set_checked_ids([_GOLD_TOTAL])
        self.assertEqual(panel.mode_combo.currentText(), "条件使用")
        self.assertTrue(panel.mode_combo.isEnabled())
        self.assertFalse(panel.fallback_container.isHidden())
        self.assertEqual(
            self._draft().round_instrument_policies[0],
            InstrumentPolicy(
                mode=InstrumentPolicyMode.CONDITIONAL,
                fallback_order=(_GOLD_TOTAL,),
            ),
        )
        self._build()

    def test_instrument_group_change_removes_invalid_and_reconciles(self) -> None:
        page: AutoAuctionPage = self.page
        self._select_role()
        p1: RoundPolicyPanel = self._panel(1)
        p2: RoundPolicyPanel = self._panel(2)
        p3: RoundPolicyPanel = self._panel(3)
        p4: RoundPolicyPanel = self._panel(4)
        # R1 DIRECT: [LARGE_APPRAISAL, GOLD_TOTAL, GOLD_CELLS]
        p1.primary_list.set_checked_ids([_LARGE_APPRAISAL, _GOLD_TOTAL, _GOLD_CELLS])
        # R2 CONDITIONAL: 主选 GOLD_TOTAL；候补 [LARGE_SIZE, GOLD_TOTAL]；条件保留。
        p2.primary_list.set_checked_ids([_GOLD_TOTAL])
        self._select_mode(InstrumentPolicyMode.CONDITIONAL, 2)
        p2.fallback_list.set_checked_ids([_LARGE_SIZE, _GOLD_TOTAL])
        self._enable_condition(2, 1, ConditionKind.TOTAL_CELLS_ABOVE, threshold=100)
        # R3 CONDITIONAL: 主选 LARGE_SIZE、候补 GOLD_TOTAL（仅候补失效）。
        p3.primary_list.set_checked_ids([_LARGE_SIZE])
        self._select_mode(InstrumentPolicyMode.CONDITIONAL, 3)
        p3.fallback_list.set_checked_ids([_GOLD_TOTAL])
        # R4 DIRECT: 只选了 TWO_CELL_AVERAGE（新组没有 → 全空 → NONE）。
        p4.primary_list.set_checked_ids([_TWO_CELL_AVERAGE])

        new_group: InstrumentGroup = InstrumentGroup.APPRAISAL_ADVANCED
        self._select_group(new_group)
        hint: QLabel = page.group_change_hint_label
        self.assertFalse(hint.isHidden())
        hint_text: str = hint.text()
        self.assertEqual(
            hint_text, "已移除：金品估值仪器、金品占格仪器、二格均价仪器"
        )

        # R1：只保留仍在组内的 LARGE_APPRAISAL；顺序/模式正确；旧行控件已摘除。
        self.assertEqual(p1.primary_list.checked_ids(), (_LARGE_APPRAISAL,))
        self.assertEqual(
            self._child(QLabel, "r1_primary_order_LARGE_APPRAISAL").text(), "1."
        )
        self.assertEqual(p1.mode_combo.currentText(), "直接使用")
        self.assertTrue(p1.mode_combo.isEnabled())
        self.assertIsNone(page.findChild(QCheckBox, "r1_primary_check_GOLD_TOTAL"))
        self.assertIsNone(page.findChild(QCheckBox, "r1_primary_check_GOLD_CELLS"))
        new_codes: set[str] = {
            checkbox.objectName()
            for checkbox in p1.primary_list.findChildren(QCheckBox)
            if "_check_" in checkbox.objectName()
        }
        self.assertEqual(
            new_codes,
            {f"r1_primary_check_{i.name}" for i in new_group.instruments},
        )
        # R2：主选 GOLD_TOTAL 被移除；候补只保留 LARGE_SIZE → 仍可作仅候补条件策略。
        self.assertEqual(p2.primary_list.checked_ids(), ())
        self.assertEqual(p2.fallback_list.checked_ids(), (_LARGE_SIZE,))
        self.assertEqual(p2.mode_combo.currentText(), "条件使用")
        self.assertTrue(p2.mode_combo.isEnabled())
        self.assertIsNone(page.findChild(QCheckBox, "r2_fallback_check_GOLD_TOTAL"))
        self.assertFalse(p2.fallback_container.isHidden())
        # R3：主选 LARGE_SIZE 保留，候补被移除 → 仍条件使用（主选非空）。
        self.assertEqual(p3.primary_list.checked_ids(), (_LARGE_SIZE,))
        self.assertEqual(p3.fallback_list.checked_ids(), ())
        self.assertEqual(p3.mode_combo.currentText(), "条件使用")
        self.assertTrue(p3.mode_combo.isEnabled())
        # R4：唯一选择失效 → 回到 NONE、使用方式置灰、条件区隐藏。
        self.assertEqual(p4.primary_list.checked_ids(), ())
        self.assertEqual(p4.mode_combo.currentText(), "不使用")
        self.assertFalse(p4.mode_combo.isEnabled())
        self.assertTrue(p4.fallback_container.isHidden())
        self.assertTrue(p4.condition_container.isHidden())
        self.assertIsNone(page.findChild(QCheckBox, "r4_primary_check_TWO_CELL_AVERAGE"))
        # R5 未配置仍为 NONE。
        self.assertEqual(self._panel(5).mode_combo.currentText(), "不使用")

        draft: RunConfigDraft = self._draft()
        policies: tuple[InstrumentPolicy, ...] = draft.round_instrument_policies
        self.assertEqual(
            policies[0],
            InstrumentPolicy(
                mode=InstrumentPolicyMode.DIRECT,
                primary_order=(_LARGE_APPRAISAL,),
            ),
        )
        self.assertEqual(
            policies[1],
            InstrumentPolicy(
                mode=InstrumentPolicyMode.CONDITIONAL,
                fallback_order=(_LARGE_SIZE,),
                conditions=(
                    ConditionRule(
                        kind=ConditionKind.TOTAL_CELLS_ABOVE,
                        enabled=True,
                        threshold=100,
                    ),
                ),
            ),
        )
        self.assertEqual(
            policies[2],
            InstrumentPolicy(
                mode=InstrumentPolicyMode.CONDITIONAL,
                primary_order=(_LARGE_SIZE,),
            ),
        )
        self.assertEqual(policies[3], no_instrument())
        self.assertEqual(policies[5], no_instrument())
        for policy in policies:
            for instrument in policy.primary_order + policy.fallback_order:
                self.assertIn(instrument, new_group.instruments)
        built: BuiltRun = build_run_config(draft, catalog=self.catalog)
        self.assertEqual(built.config.instrument_group, new_group)
        self.assertEqual(len(built.config.round_instrument_policies), 6)

    def test_instrument_group_change_without_removals_keeps_hint_hidden(self) -> None:
        page: AutoAuctionPage = self.page
        self._select_role()
        self._select_group(InstrumentGroup.SUPER_APPRAISAL)
        hint: QLabel = page.group_change_hint_label
        self.assertTrue(hint.isHidden())
        self.assertEqual(hint.text(), "")
        self.assertEqual(self._draft().round_instrument_policies, (no_instrument(),) * 6)
        self._build()
        # 回到初始组同样不显示“无移除”提示；选择仍为空时策略合法。
        self._select_group(_GROUP)
        self.assertTrue(hint.isHidden())
        self.assertEqual(hint.text(), "")
        self.assertEqual(self._draft().round_instrument_policies, (no_instrument(),) * 6)


# ============================================================================
# 条件行
# ============================================================================
class AutoConditionTests(AutoPageTestBase):
    def _conditional_panel(self, round_no: int = 1) -> RoundPolicyPanel:
        self._select_role()
        panel: RoundPolicyPanel = self._panel(round_no)
        panel.primary_list.set_checked_ids([_LARGE_APPRAISAL])
        self._select_mode(InstrumentPolicyMode.CONDITIONAL, round_no)
        return panel

    def _shape_checkbox(
        self, shape: GridShape, round_no: int = 1, row_no: int = 1
    ) -> QCheckBox:
        return self._check(
            f"r{round_no}_cond{row_no}_shape_{shape.rows}x{shape.cols}_check"
        )

    def _quality_checkbox(
        self, quality: Quality, round_no: int = 1, row_no: int = 1
    ) -> QCheckBox:
        return self._check(
            f"r{round_no}_cond{row_no}_quality_{quality.name.lower()}_check"
        )

    def test_three_condition_rows_default_disabled_and_not_collected(self) -> None:
        panel: RoundPolicyPanel = self._conditional_panel(1)
        self.assertEqual(len(panel.condition_rows), 3)
        for index, row in enumerate(panel.condition_rows, start=1):
            self.assertEqual(row.objectName(), f"r1_cond{index}_row")
            self.assertFalse(row.enable_check.isChecked())
            self.assertFalse(row.kind_combo.isEnabled())
            self.assertTrue(row.value_stack.isHidden())
            self.assertFalse(row.shape_any_check.isEnabled())
            self.assertFalse(row.quality_any_check.isEnabled())
            self.assertFalse(row.box_combo.isEnabled())
            self.assertFalse(row.buff_combo.isEnabled())
            self.assertFalse(row.estimate_threshold_spin.isEnabled())
            self.assertFalse(row.cells_threshold_spin.isEnabled())
            self.assertIsNone(row.build_condition())
        self.assertIsNone(self.page.findChild(QWidget, "r1_cond4_row"))
        policy: InstrumentPolicy = self._draft().round_instrument_policies[0]
        self.assertIs(policy.mode, InstrumentPolicyMode.CONDITIONAL)
        self.assertEqual(policy.conditions, ())
        self._build()

    def test_condition_kind_options_and_value_area_switching(self) -> None:
        panel: RoundPolicyPanel = self._conditional_panel(1)
        row: ConditionRowWidget = panel.condition_rows[0]
        self.assertEqual(
            self._texts(row.kind_combo),
            [
                "存在轮廓",
                "存在品质",
                "箱子类型",
                "场地 buff",
                "系统估价大于",
                "总格数大于",
            ],
        )
        row.enable_check.setChecked(True)
        self.assertTrue(row.kind_combo.isEnabled())
        self.assertFalse(row.value_stack.isHidden())
        self._show_page()
        expected_pages: tuple[str, ...] = (
            "r1_cond1_shape_page",
            "r1_cond1_quality_page",
            "r1_cond1_box_page",
            "r1_cond1_buff_page",
            "r1_cond1_estimate_page",
            "r1_cond1_cells_page",
        )
        for index, (kind, _) in enumerate(_KIND_TEXT.items()):
            with self.subTest(kind=kind.value):
                self._set_kind(row, kind)
                self._pump(2)
                self.assertEqual(row.kind_combo.currentText(), _KIND_TEXT[kind])
                self.assertEqual(row.value_stack.currentIndex(), index)
                current: QWidget | None = row.value_stack.currentWidget()
                if current is None:
                    self.fail("当前条件值页不存在")
                self.assertEqual(current.objectName(), expected_pages[index])
                self.assertTrue(current.isVisible())
                for other_index, other_name in enumerate(expected_pages):
                    if other_index == index:
                        continue
                    other: QWidget | None = self.page.findChild(QWidget, other_name)
                    if other is None:
                        self.fail(f"找不到控件 {other_name}")
                    self.assertFalse(other.isVisible(), other_name)
        # 阈值控件范围：系统估价 0..50,000,000；总格数 0..250。
        self.assertEqual(row.estimate_threshold_spin.maximum(), 50_000_000)
        self.assertEqual(row.cells_threshold_spin.maximum(), 250)

    def test_shapes_use_all_25_grid_shapes_in_order(self) -> None:
        panel: RoundPolicyPanel = self._conditional_panel(1)
        row: ConditionRowWidget = panel.condition_rows[0]
        row.enable_check.setChecked(True)
        self._set_kind(row, ConditionKind.SHAPE_EXISTS)
        self.assertEqual(len(ALL_GRID_SHAPES), 25)
        shape_checks: list[QCheckBox] = []
        for shape in ALL_GRID_SHAPES:
            checkbox: QCheckBox = self._shape_checkbox(shape)
            shape_checks.append(checkbox)
            self.assertEqual(checkbox.text(), f"{shape.rows}×{shape.cols}")
            self.assertIn("行×列", checkbox.accessibleName())
        self.assertEqual(len(shape_checks), 25)
        self.assertTrue(row.shape_any_check.isChecked())
        self.assertTrue(all(not checkbox.isChecked() for checkbox in shape_checks))
        self.assertTrue(all(not checkbox.isEnabled() for checkbox in shape_checks))
        # 默认“不限制” → shapes=()。
        condition: ConditionRule = self._require_condition(row)
        self.assertIs(condition.kind, ConditionKind.SHAPE_EXISTS)
        self.assertEqual(condition.shapes, ())
        self.assertIs(condition.enabled, True)
        # 取消“不限制”后可选具体轮廓；点击顺序不决定收集顺序（按形状顺序）。
        row.shape_any_check.click()
        self.assertTrue(all(checkbox.isEnabled() for checkbox in shape_checks))
        self._shape_checkbox(GridShape(5, 5)).click()
        self._shape_checkbox(GridShape(1, 2)).click()
        self._shape_checkbox(GridShape(1, 1)).click()
        condition = self._require_condition(row)
        self.assertEqual(
            condition.shapes,
            (GridShape(1, 1), GridShape(1, 2), GridShape(5, 5)),
        )
        policy: InstrumentPolicy = self._draft().round_instrument_policies[0]
        self.assertEqual(policy.conditions, (condition,))
        self._build()
        # 勾选“不限制”：清空并禁用具体项，条件为空元组。
        row.shape_any_check.click()
        self.assertTrue(row.shape_any_check.isChecked())
        self.assertTrue(all(not checkbox.isChecked() for checkbox in shape_checks))
        self.assertTrue(all(not checkbox.isEnabled() for checkbox in shape_checks))
        condition = self._require_condition(row)
        self.assertEqual(condition.shapes, ())
        # UI 上具体项此时被禁用：直接点击无效，必须先取消“不限制”再勾选。
        blocked: QCheckBox = self._shape_checkbox(GridShape(2, 3))
        blocked.click()
        self.assertFalse(blocked.isChecked())
        condition = self._require_condition(row)
        self.assertEqual(condition.shapes, ())
        # 程序性 setChecked(True) 具体项仍会反选“不限制”以保持互斥（并启用具体项）。
        target: QCheckBox = self._shape_checkbox(GridShape(3, 4))
        target.setChecked(True)
        self.assertFalse(row.shape_any_check.isChecked())
        self.assertTrue(target.isEnabled())
        condition = self._require_condition(row)
        self.assertEqual(condition.shapes, (GridShape(3, 4),))
        # 再勾“不限制”会清空具体项。
        row.shape_any_check.setChecked(True)
        self.assertFalse(target.isChecked())
        condition = self._require_condition(row)
        self.assertEqual(condition.shapes, ())
        # 取消“不限制”但一个具体项都不选 → 同样 shapes=()（不限制）。
        row.shape_any_check.setChecked(False)
        condition = self._require_condition(row)
        self.assertEqual(condition.shapes, ())

    def test_qualities_use_six_values_without_unknown_and_wildcard(self) -> None:
        panel: RoundPolicyPanel = self._conditional_panel(1)
        row: ConditionRowWidget = panel.condition_rows[0]
        row.enable_check.setChecked(True)
        self._set_kind(row, ConditionKind.QUALITY_EXISTS)
        expected: tuple[Quality, ...] = (
            Quality.WHITE,
            Quality.GREEN,
            Quality.BLUE,
            Quality.PURPLE,
            Quality.GOLD,
            Quality.RED,
        )
        self.assertEqual(len(self._texts(row.kind_combo)), 6)
        checks: dict[Quality, QCheckBox] = {}
        for quality in expected:
            checkbox: QCheckBox = self._quality_checkbox(quality)
            checks[quality] = checkbox
            self.assertEqual(checkbox.text(), quality.value)
        self.assertEqual(len(checks), 6)
        self.assertNotIn("未知", [checkbox.text() for checkbox in checks.values()])
        self.assertIsNone(
            self.page.findChild(QCheckBox, "r1_cond1_quality_unknown_check")
        )
        # 默认不限制。
        self.assertTrue(row.quality_any_check.isChecked())
        self.assertTrue(all(not cb.isEnabled() for cb in checks.values()))
        condition: ConditionRule = self._require_condition(row)
        self.assertIs(condition.kind, ConditionKind.QUALITY_EXISTS)
        self.assertEqual(condition.qualities, ())
        # 取消不限制 → 先点金色再点白色；结果按品质顺序。
        row.quality_any_check.click()
        self._quality_checkbox(Quality.GOLD).click()
        self._quality_checkbox(Quality.WHITE).click()
        self._quality_checkbox(Quality.RED).click()
        condition = self._require_condition(row)
        self.assertEqual(
            condition.qualities, (Quality.WHITE, Quality.GOLD, Quality.RED)
        )
        self.assertEqual(
            self._draft().round_instrument_policies[0].conditions, (condition,)
        )
        self._build()
        # 不限制互斥：勾选不限制清空并禁用；程序性 setChecked(True) 具体项反选通配。
        row.quality_any_check.click()
        self.assertTrue(all(not cb.isChecked() for cb in checks.values()))
        self.assertTrue(all(not cb.isEnabled() for cb in checks.values()))
        target: QCheckBox = checks[Quality.PURPLE]
        target.setChecked(True)
        self.assertFalse(row.quality_any_check.isChecked())
        condition = self._require_condition(row)
        self.assertEqual(condition.qualities, (Quality.PURPLE,))

    def test_box_and_buff_conditions_map_none_and_selected_values(self) -> None:
        panel: RoundPolicyPanel = self._conditional_panel(1)
        row: ConditionRowWidget = panel.condition_rows[0]
        row.enable_check.setChecked(True)
        self._set_kind(row, ConditionKind.BOX_IS)
        self.assertEqual(row.box_combo.currentText(), "不限制")
        self.assertEqual(row.box_combo.count(), 1 + 16)
        self.assertEqual(
            self._texts(row.box_combo)[1:], [box.value for box in BoxType]
        )
        condition: ConditionRule = self._require_condition(row)
        self.assertIs(condition.kind, ConditionKind.BOX_IS)
        self.assertIsNone(condition.box)
        self.assertEqual(
            (condition.shapes, condition.qualities, condition.buff, condition.threshold),
            ((), (), None, 0),
        )
        box_index: int = row.box_combo.findText(BoxType.CORAL_GLAZED.value)
        self.assertGreater(box_index, 0)
        row.box_combo.setCurrentIndex(box_index)
        condition = self._require_condition(row)
        self.assertIs(condition.box, BoxType.CORAL_GLAZED)
        self.assertIsNone(condition.buff)
        self.assertEqual(condition.threshold, 0)
        self._build()

        # 切换到场地 buff：默认不限制 → None；选具体值后只映射 buff。
        self._set_kind(row, ConditionKind.BUFF_IS)
        self.assertEqual(row.buff_combo.currentText(), "不限制")
        self.assertEqual(row.buff_combo.count(), 1 + 7)
        self.assertEqual(
            self._texts(row.buff_combo)[1:], [buff.value for buff in FieldBuff]
        )
        condition = self._require_condition(row)
        self.assertIs(condition.kind, ConditionKind.BUFF_IS)
        self.assertIsNone(condition.buff)
        self.assertIsNone(condition.box)
        buff_index: int = row.buff_combo.findText(FieldBuff.DARK.value)
        self.assertGreater(buff_index, 0)
        row.buff_combo.setCurrentIndex(buff_index)
        condition = self._require_condition(row)
        self.assertIs(condition.buff, FieldBuff.DARK)
        self.assertIsNone(condition.box)
        self.assertEqual(
            (condition.shapes, condition.qualities, condition.threshold), ((), (), 0)
        )
        self.assertEqual(
            self._draft().round_instrument_policies[0].conditions, (condition,)
        )
        self._build()

    def test_estimate_and_cells_thresholds_zero_means_unrestricted(self) -> None:
        panel: RoundPolicyPanel = self._conditional_panel(1)
        row: ConditionRowWidget = panel.condition_rows[0]
        row.enable_check.setChecked(True)
        self._set_kind(row, ConditionKind.SYSTEM_ESTIMATE_ABOVE)
        self.assertEqual(row.estimate_threshold_spin.value(), 0)
        condition: ConditionRule = self._require_condition(row)
        self.assertIs(condition.kind, ConditionKind.SYSTEM_ESTIMATE_ABOVE)
        self.assertEqual(condition.threshold, 0)
        self.assertEqual(condition.shapes, ())
        self.assertEqual(condition.qualities, ())
        self.assertIsNone(condition.box)
        self.assertIsNone(condition.buff)
        row.estimate_threshold_spin.setValue(5_000_000)
        condition = self._require_condition(row)
        self.assertEqual(condition.threshold, 5_000_000)
        self.assertEqual(
            self._draft().round_instrument_policies[0].conditions, (condition,)
        )
        self._build()
        # 切到总格数阈值：自己的 spin 默认 0（未设限），不受估价阈值隐藏值影响。
        self._set_kind(row, ConditionKind.TOTAL_CELLS_ABOVE)
        condition = self._require_condition(row)
        self.assertIs(condition.kind, ConditionKind.TOTAL_CELLS_ABOVE)
        self.assertEqual(condition.threshold, 0)
        row.cells_threshold_spin.setValue(120)
        condition = self._require_condition(row)
        self.assertEqual(condition.threshold, 120)
        self.assertEqual(
            (condition.shapes, condition.qualities, condition.box, condition.buff),
            ((), (), None, None),
        )
        self.assertEqual(
            self._draft().round_instrument_policies[0].conditions, (condition,)
        )
        self._build()
        row.cells_threshold_spin.setValue(250)
        condition = self._require_condition(row)
        self.assertEqual(condition.threshold, 250)

    def test_only_enabled_rows_are_collected_up_to_three(self) -> None:
        panel: RoundPolicyPanel = self._conditional_panel(1)
        row1, row2, row3 = panel.condition_rows
        # 配置第 1/3 行并启用；第 2 行先配置、但保持未启用。
        row1.enable_check.setChecked(True)
        self._set_kind(row1, ConditionKind.SYSTEM_ESTIMATE_ABOVE)
        row1.estimate_threshold_spin.setValue(111)
        self._set_kind(row2, ConditionKind.TOTAL_CELLS_ABOVE)
        row2.cells_threshold_spin.setValue(7)
        row3.enable_check.setChecked(True)
        self._set_kind(row3, ConditionKind.BOX_IS)
        row3.box_combo.setCurrentIndex(row3.box_combo.findText(BoxType.CORAL_LEATHER.value))
        self.assertFalse(row2.enable_check.isChecked())
        policy: InstrumentPolicy = self._draft().round_instrument_policies[0]
        self.assertEqual(len(policy.conditions), 2)
        self.assertIs(policy.conditions[0].kind, ConditionKind.SYSTEM_ESTIMATE_ABOVE)
        self.assertEqual(policy.conditions[0].threshold, 111)
        self.assertIs(policy.conditions[1].kind, ConditionKind.BOX_IS)
        self.assertIs(policy.conditions[1].box, BoxType.CORAL_LEATHER)
        self.assertTrue(all(condition.enabled is True for condition in policy.conditions))
        self._build()
        # 启用第 2 行 → 3 条，按行顺序排列；不存在第 4 行。
        row2.enable_check.setChecked(True)
        policy = self._draft().round_instrument_policies[0]
        self.assertEqual(len(policy.conditions), 3)
        self.assertEqual(
            [condition.kind for condition in policy.conditions],
            [
                ConditionKind.SYSTEM_ESTIMATE_ABOVE,
                ConditionKind.TOTAL_CELLS_ABOVE,
                ConditionKind.BOX_IS,
            ],
        )
        self.assertEqual(policy.conditions[1].threshold, 7)
        self.assertEqual(len(panel.condition_rows), 3)
        self.assertIsNone(self.page.findChild(QWidget, "r1_cond4_row"))
        self._build()
        # 即使三行都启用，也刚好 3 条，合法。
        self.assertEqual(len(self._draft().round_instrument_policies[0].conditions), 3)

    def test_enabled_empty_condition_row_generates_valid_rule(self) -> None:
        panel: RoundPolicyPanel = self._conditional_panel(1)
        row: ConditionRowWidget = panel.condition_rows[0]
        row.enable_check.setChecked(True)  # 不改其他：类型=存在轮廓、不限制
        condition: ConditionRule = self._require_condition(row)
        self.assertEqual(
            condition,
            ConditionRule(
                kind=ConditionKind.SHAPE_EXISTS, enabled=True, shapes=()
            ),
        )
        policy: InstrumentPolicy = self._draft().round_instrument_policies[0]
        self.assertEqual(policy.conditions, (condition,))
        self._build()
        # 旧的内联“条件恒真/R1 不成立”帮助文案不再渲染。
        self.assertIsNone(self.page.findChild(QLabel, "condition_help_label"))

    def test_cells_help_button_visibility_follows_enabled_cells_kind(self) -> None:
        page: AutoAuctionPage = self.page
        self._show_page()
        self._select_role()
        for round_no in range(1, 6):
            page.round_tabs.setCurrentIndex(round_no - 1)
            self._pump(3)
            panel: RoundPolicyPanel = self._panel(round_no)
            panel.primary_list.set_checked_ids([_LARGE_APPRAISAL])
            self._select_mode(InstrumentPolicyMode.CONDITIONAL, round_no)
            self._pump(3)
            self.assertFalse(panel.condition_container.isHidden())
            for row_no, row in enumerate(panel.condition_rows, start=1):
                with self.subTest(round_no=round_no, row_no=row_no):
                    help_button = row.findChild(
                        HelpIcon,
                        f"r{round_no}_cond{row_no}_cells_help_button",
                    )
                    self.assertIsNotNone(help_button)
                    if help_button is None:
                        continue
                    self.assertEqual(help_button.toolTip(), _CELLS_HELP_TOOLTIP)
                    self.assertFalse(help_button.isVisible(), "未启用条件行中应隐藏")

                    row.enable_check.setChecked(True)
                    self._set_kind(row, ConditionKind.TOTAL_CELLS_ABOVE)
                    self._pump(2)
                    self.assertTrue(help_button.isVisible(), "启用且选总格数后应显示")
                    self.assertTrue(help_button.isEnabled())

                    if round_no == 1 and row_no == 1:
                        help_button.setFocus()
                        self._pump(2)
                        help_button.click()
                        self._pump(2)
                        self.assertEqual(QToolTip.text(), _CELLS_HELP_TOOLTIP)

                    # 仅当“总格数”值页可见时显示；切到其他条件类型即隐藏。
                    self._set_kind(row, ConditionKind.SYSTEM_ESTIMATE_ABOVE)
                    self._pump(2)
                    self.assertFalse(help_button.isVisible())

                    # 类型仍是总格数但行未启用，也必须隐藏。
                    row.enable_check.setChecked(False)
                    self._set_kind(row, ConditionKind.TOTAL_CELLS_ABOVE)
                    self._pump(2)
                    self.assertFalse(help_button.isVisible())
        QToolTip.hideText()
        self._pump(2)

    def test_condition_reset_when_leaving_conditional_and_policy_stays_valid(self) -> None:
        self._select_role()
        panel: RoundPolicyPanel = self._panel(1)
        panel.primary_list.set_checked_ids([_LARGE_APPRAISAL])
        self._select_mode(InstrumentPolicyMode.CONDITIONAL, 1)
        self._enable_condition(1, 1, ConditionKind.TOTAL_CELLS_ABOVE, threshold=50)
        self.assertEqual(len(self._draft().round_instrument_policies[0].conditions), 1)
        # 切 DIRECT：条件清空、隐藏；R1 策略合法。
        self._select_mode(InstrumentPolicyMode.DIRECT, 1)
        self.assertTrue(panel.condition_container.isHidden())
        self.assertFalse(panel.condition_rows[0].enable_check.isChecked())
        self.assertEqual(self._draft().round_instrument_policies[0].conditions, ())
        self._build()
        # 再切 CONDITIONAL：条件区重新显示，之前的条件不会残留。
        self._select_mode(InstrumentPolicyMode.CONDITIONAL, 1)
        self.assertFalse(panel.condition_container.isHidden())
        self.assertEqual(panel.condition_rows[0].cells_threshold_spin.value(), 0)
        self.assertEqual(self._draft().round_instrument_policies[0].conditions, ())
        self._build()


# ============================================================================
# 运行状态、锁定、按钮与错误
# ============================================================================
class AutoRunStateTests(AutoPageTestBase):
    def _running(self) -> None:
        self.page.set_running_state(True)

    def test_buttons_emit_signals_and_page_does_not_self_disable_start(self) -> None:
        page: AutoAuctionPage = self.page
        started: list[int] = []
        stopped: list[int] = []
        page.start_requested.connect(lambda: started.append(1))
        page.stop_requested.connect(lambda: stopped.append(1))
        page.start_button.click()
        self.assertEqual(started, [1])
        # 页面只发信号，不禁用开始按钮（防重复由 MainWindow 负责）。
        self.assertTrue(page.start_button.isEnabled())
        page.start_button.click()
        self.assertEqual(started, [1, 1])
        self.assertEqual(stopped, [])
        page.set_running_state(True)
        page.start_button.click()
        page.stop_button.click()
        self.assertEqual(started, [1, 1])
        self.assertEqual(stopped, [1])
        page.set_running_state(True, stopping=True)
        page.stop_button.click()
        self.assertEqual(stopped, [1])
        page.set_running_state(False)
        page.stop_button.click()
        self.assertEqual(stopped, [1])
        page.start_button.click()
        self.assertEqual(started, [1, 1, 1])

    def test_running_state_locks_every_form_control_and_keeps_status_scrollable(self) -> None:
        page: AutoAuctionPage = self.page
        self._select_role()
        p1: RoundPolicyPanel = self._panel(1)
        p1.primary_list.set_checked_ids([_GOLD_TOTAL])
        self._select_mode(InstrumentPolicyMode.CONDITIONAL, 1)
        p1.fallback_list.set_checked_ids([_GOLD_CELLS])
        self._enable_condition(1, 1, ConditionKind.TOTAL_CELLS_ABOVE, threshold=20)
        self._show_page()
        page.set_running_state(True)
        self._pump(2)
        # 表单根内全部后代（含 tabs、模型、预算、启动确认）一律禁用。
        descendants: list[QWidget] = page.form_root.findChildren(QWidget)
        self.assertGreater(len(descendants), 500)
        enabled: list[str] = [
            f"{widget.objectName() or widget.__class__.__name__}"
            for widget in descendants
            if widget.isEnabled()
        ]
        self.assertEqual(enabled, [], f"运行中仍有可用表单控件：{enabled[:10]}")
        for widget in (
            page.venue_combo,
            page.assistant_combo,
            page.instrument_group_combo,
            page.valuation_model_combo,
            page.valuation_config_combo,
            page.bidding_model_combo,
            page.budget_ratio_spin,
            page.budget_offset_spin,
            page.exit_strategy_combo,
            page.report_check_checkbox,
            page.pending_clear_checkbox,
            page.round_tabs,
            p1.mode_combo,
            p1.primary_list,
            p1.condition_rows[0].enable_check,
            page.special_budget_spins[4],
            page.max_games_spin,
            p1.combinator_combo,
        ):
            self.assertFalse(widget.isEnabled(), widget.objectName())
        # 状态区、错误区、滚动区、停止按钮仍可用；开始按钮禁用防重复。
        self.assertFalse(page.start_button.isEnabled())
        self.assertTrue(page.stop_button.isEnabled())
        self.assertEqual(page.stop_button.text(), "停止")
        self.assertTrue(page.scroll_area.isEnabled())
        self.assertTrue(page.status_panel.isEnabled())
        self.assertTrue(page.status_label.isEnabled())
        self.assertTrue(page.error_label.isEnabled())
        self.assertFalse(self._child(QToolButton, "section_budget_toggle").isEnabled())
        # 运行中可滚动（滚动条仍可用），状态区不受滚动位置影响。
        bar: QScrollBar = page.scroll_area.verticalScrollBar()
        self.assertTrue(bar.isEnabled())
        bar.setValue(max(1, bar.maximum() // 2))
        self.assertGreater(bar.value(), 0)
        self.assertTrue(page.status_label.isVisible())
        # 重复调用幂等。
        page.set_running_state(True)
        self.assertFalse(page.start_button.isEnabled())
        self.assertTrue(page.stop_button.isEnabled())
        self.assertEqual(enabled, [
            f"{widget.objectName() or widget.__class__.__name__}"
            for widget in page.form_root.findChildren(QWidget)
            if widget.isEnabled()
        ])

    def test_stopping_state_disables_stop_button_and_shows_status_then_restores(self) -> None:
        page: AutoAuctionPage = self.page
        self._select_role()
        p1: RoundPolicyPanel = self._panel(1)
        p1.primary_list.set_checked_ids([_GOLD_TOTAL])
        self._select_mode(InstrumentPolicyMode.CONDITIONAL, 1)
        self._enable_condition(1, 1, ConditionKind.TOTAL_CELLS_ABOVE, threshold=20)
        p2: RoundPolicyPanel = self._panel(2)  # 未选道具：解锁后 mode 仍应置灰
        page.set_running_state(True)
        self.assertEqual(page.status_label.text(), "运行中")
        page.set_running_state(True, stopping=True)
        self.assertFalse(page.start_button.isEnabled())
        self.assertFalse(page.stop_button.isEnabled())
        self.assertEqual(page.stop_button.text(), "正在停止…")
        self.assertEqual(page.status_label.text(), STOPPING_STATUS)
        self.assertEqual(page.status_label.text(), "正在停止…")
        for _ in range(2):
            page.set_running_state(True, stopping=True)
            self.assertFalse(page.stop_button.isEnabled())
            self.assertEqual(page.stop_button.text(), "正在停止…")
            self.assertEqual(page.status_label.text(), "正在停止…")
        # 恢复：所有表单重新可用 + 联动置灰重新计算 + 按钮复位。
        page.set_running_state(False)
        self._pump(2)
        self.assertTrue(page.form_root.isEnabled())
        self.assertTrue(page.start_button.isEnabled())
        self.assertFalse(page.stop_button.isEnabled())
        self.assertEqual(page.stop_button.text(), "停止")
        self.assertEqual(page.status_label.text(), "待机")
        for widget in (
            page.venue_combo,
            page.assistant_combo,
            page.instrument_group_combo,
            page.valuation_model_combo,
            page.valuation_config_combo,
            page.bidding_model_combo,
            page.budget_ratio_spin,
            page.budget_offset_spin,
            page.special_budget_spins[4],
            page.exit_strategy_combo,
            page.report_check_checkbox,
            page.pending_clear_checkbox,
            page.round_tabs,
            page.max_games_spin,
            self._child(QToolButton, "section_budget_toggle"),
        ):
            self.assertTrue(widget.isEnabled(), widget.objectName())
        # 有选道具的 R1：mode 可用，条件联动的启用状态保留。
        self.assertTrue(p1.mode_combo.isEnabled())
        self.assertTrue(p1.condition_rows[0].enable_check.isEnabled())
        self.assertTrue(p1.condition_rows[0].cells_threshold_spin.isEnabled())
        # 未选道具的 R2：mode 仍置灰，失败/恢复不会把置灰联动弄丢。
        self.assertFalse(p2.mode_combo.isEnabled())
        self.assertEqual(p2.mode_combo.currentText(), "不使用")
        self.assertTrue(p2.condition_container.isHidden())
        self.assertFalse(p2.condition_rows[0].enable_check.isEnabled())
        # 退出阈值非 THRESHOLD：解锁后容器仍隐藏/禁用。
        self.assertTrue(page.exit_threshold_container.isHidden())
        self.assertFalse(page.exit_threshold_container.isEnabled())
        # 再调一次 False 幂等。
        page.set_running_state(False)
        self.assertTrue(page.start_button.isEnabled())
        self.assertFalse(page.stop_button.isEnabled())
        # 已收集的配置未被锁定/恢复改变。
        policy: InstrumentPolicy = self._draft().round_instrument_policies[0]
        self.assertIs(policy.mode, InstrumentPolicyMode.CONDITIONAL)
        self.assertEqual(policy.primary_order, (_GOLD_TOTAL,))
        self.assertEqual(len(policy.conditions), 1)

    def test_start_sequence_without_snapshot_shows_running_not_idle(self) -> None:
        page: AutoAuctionPage = self.page
        self._select_role()
        page.clear_launch_flags()
        page.set_form_error(None)
        page.set_running_state(True)
        page.set_run_feedback(snapshot=None, events=(), error="")
        self.assertEqual(page.status_label.text(), "运行中")
        self.assertEqual(page.phase_label.text(), "—")
        self.assertEqual(page.round_label.text(), "—")
        self.assertEqual(page.saved_label.text(), "0")
        self.assertEqual(page.error_label.text(), "")
        # 默认参数（None）与显式空串同样表示“运行中/正在启动”。
        page.set_run_feedback(snapshot=None, events=(), error=None)
        self.assertEqual(page.status_label.text(), "运行中")
        self.assertFalse(page.start_button.isEnabled())
        self.assertTrue(page.stop_button.isEnabled())
        # 未运行的普通页面不被错误地标成“运行中”。
        page.set_running_state(False)
        self.assertEqual(page.status_label.text(), "待机")
        page.set_run_feedback(snapshot=None, events=(), error=None)
        self.assertEqual(page.status_label.text(), "待机")
        page.set_run_feedback(snapshot=None, events=(), error="")
        self.assertEqual(page.status_label.text(), "待机")

    def test_stopping_then_terminal_snapshot_then_unlock_flow(self) -> None:
        page: AutoAuctionPage = self.page
        self._select_role()
        page.set_running_state(True)
        page.set_run_feedback(snapshot=None, events=(), error="")
        running: RunSnapshot = make_snapshot(
            round_no=2, round_state=RoundState.BIDDING, saved_games=1, event_seq=2
        )
        page.set_run_feedback(
            running,
            (make_event(1, "R2：决定出价 100000", round_no=2),),
            None,
        )
        self.assertEqual(page.status_label.text(), "运行中")
        self.assertEqual(page.phase_label.text(), "对局中 · 出价决策")
        self.assertEqual(page.round_label.text(), "R2")
        self.assertEqual(page.saved_label.text(), "1")
        self.assertEqual(page.last_event_label.text(), "R2：决定出价 100000")
        # 请求停止：状态区与按钮同时体现“正在停止…”。
        page.set_running_state(True, stopping=True)
        self.assertEqual(page.status_label.text(), "正在停止…")
        self.assertEqual(page.stop_button.text(), "正在停止…")
        self.assertFalse(page.stop_button.isEnabled())
        self.assertFalse(page.start_button.isEnabled())
        # 停止中仍轮询到 RUNNING：保持“正在停止…”，事件照常更新。
        page.set_run_feedback(
            running,
            (make_event(2, "正在等待本轮结束", round_no=2),),
            None,
        )
        self.assertEqual(page.status_label.text(), "正在停止…")
        self.assertEqual(page.last_event_label.text(), "正在等待本轮结束")
        self.assertEqual(page.round_label.text(), "R2")
        # 终态：显示最终中文状态，不被“正在停止…”覆盖。
        terminal: RunSnapshot = make_snapshot(
            status=RunStatus.STOPPED,
            session_state=SessionState.STOPPED,
            round_state=None,
            round_no=0,
            saved_games=2,
            event_seq=3,
            end_reason=RunEndReason.USER_STOPPED,
            updated_at=3.0,
        )
        page.set_run_feedback(
            terminal,
            (
                make_event(
                    3,
                    "用户请求停止，运行结束",
                    kind=EventKind.STOP_REQUESTED,
                    session_state=SessionState.STOPPED,
                    round_state=None,
                    round_no=0,
                ),
            ),
            None,
        )
        self.assertEqual(page.status_label.text(), "已停止")
        self.assertEqual(page.phase_label.text(), "已停止")
        self.assertEqual(page.round_label.text(), "—")
        self.assertEqual(page.saved_label.text(), "2")
        self.assertEqual(page.end_reason_label.text(), "用户请求停止")
        self.assertEqual(page.last_event_label.text(), "用户请求停止，运行结束")
        # 解锁后终态与错误展示保持，表单/按钮恢复。
        page.set_running_state(False)
        self.assertEqual(page.status_label.text(), "已停止")
        self.assertEqual(page.end_reason_label.text(), "用户请求停止")
        self.assertTrue(page.start_button.isEnabled())
        self.assertFalse(page.stop_button.isEnabled())
        self.assertEqual(page.stop_button.text(), "停止")
        self.assertTrue(page.form_root.isEnabled())
        self.assertTrue(page.venue_combo.isEnabled())

    def test_snapshot_fields_map_phase_round_saved_and_terminal_reason(self) -> None:
        page: AutoAuctionPage = self.page
        page.set_running_state(True)
        page.set_run_feedback(snapshot=None, events=(), error="")
        snapshot: RunSnapshot = make_snapshot(
            status=RunStatus.RUNNING,
            session_state=SessionState.IN_GAME,
            round_state=RoundState.VALUATION,
            round_no=3,
            game_index=2,
            saved_games=2,
            event_seq=7,
            message="",
            end_reason=RunEndReason.NONE,
            updated_at=2.0,
        )
        page.set_run_feedback(snapshot, (), None)
        self.assertEqual(page.status_label.text(), "运行中")
        self.assertEqual(page.phase_label.text(), "对局中 · 估价")
        self.assertEqual(page.round_label.text(), "R3")
        self.assertEqual(page.saved_label.text(), "2")
        self.assertEqual(page.end_reason_label.text(), "—")
        self.assertEqual(page.status_label.text(), run_status_text(RunStatus.RUNNING))
        # 非回合阶段（结算/保存/返回主页等）只显示会话阶段。
        page.set_run_feedback(
            make_snapshot(
                session_state=SessionState.SETTLEMENT,
                round_state=None,
                round_no=0,
                saved_games=2,
            ),
            (),
            None,
        )
        self.assertEqual(page.phase_label.text(), "结算中")
        self.assertEqual(page.round_label.text(), "—")
        page.set_run_feedback(
            make_snapshot(
                session_state=SessionState.PERSIST_GAME,
                round_state=None,
                round_no=6,
                saved_games=3,
            ),
            (),
            None,
        )
        self.assertEqual(page.phase_label.text(), "保存对局")
        self.assertEqual(page.round_label.text(), "R6")
        self.assertEqual(page.saved_label.text(), "3")

    def test_events_take_last_meaningful_message_and_empty_events_keep_it(self) -> None:
        page: AutoAuctionPage = self.page
        page.set_running_state(True)
        page.set_run_feedback(snapshot=None, events=(), error="")
        snapshot: RunSnapshot = make_snapshot(round_no=2, event_seq=2)
        events: tuple[RunEvent, ...] = (
            make_event(1, "第一条：同步回合", round_no=2),
            make_event(2, "   ", round_no=2),
            make_event(3, "R2：预估价 2,000,000，准备出价", round_no=2),
            make_event(4, "", round_no=2),
        )
        page.set_run_feedback(snapshot, events, None)
        self.assertEqual(
            page.last_event_label.text(), "R2：预估价 2,000,000，准备出价"
        )
        # 空 events：不清空已显示的最近事件。
        page.set_run_feedback(make_snapshot(round_no=3, event_seq=5), (), None)
        self.assertEqual(
            page.last_event_label.text(), "R2：预估价 2,000,000，准备出价"
        )
        self.assertEqual(page.round_label.text(), "R3")
        # 只使用本次新 events 的最后一条有意义的 message，不需要全量历史。
        page.set_run_feedback(
            make_snapshot(round_no=3, event_seq=7),
            (
                make_event(6, "R3：已使用金品估值仪器", kind=EventKind.ACTION, round_no=3),
                make_event(7, "R3：提交出价 180000", kind=EventKind.DECISION, round_no=3),
            ),
            None,
        )
        self.assertEqual(page.last_event_label.text(), "R3：提交出价 180000")
        # 全部为空白消息的批：保持原消息。
        page.set_run_feedback(
            make_snapshot(round_no=3, event_seq=8),
            (make_event(8, "   ", kind=EventKind.STATE_CHANGED, round_no=3),),
            None,
        )
        self.assertEqual(page.last_event_label.text(), "R3：提交出价 180000")

    def test_snapshot_message_seeds_last_event_only_when_no_event_message_yet(self) -> None:
        page: AutoAuctionPage = self.page
        page.set_running_state(True)
        page.set_run_feedback(snapshot=None, events=(), error="")
        page.set_run_feedback(
            make_snapshot(message="正在启动会话", round_no=0, round_state=None), (), None
        )
        self.assertEqual(page.last_event_label.text(), "正在启动会话")
        page.set_run_feedback(
            make_snapshot(message="R1 已开始", round_no=1),
            (make_event(1, "R1：采集快照", round_no=1),),
            None,
        )
        self.assertEqual(page.last_event_label.text(), "R1：采集快照")
        page.set_run_feedback(
            make_snapshot(message="R1 已开始", round_no=1), (), None
        )
        # 已有事件消息后，不用 snapshot.message 覆盖。
        self.assertEqual(page.last_event_label.text(), "R1：采集快照")

    def test_all_status_session_round_and_end_reason_mappings_are_chinese(self) -> None:
        self.assertEqual(set(RUN_STATUS_TEXT), set(RunStatus))
        self.assertEqual(set(SESSION_STATE_TEXT), set(SessionState))
        self.assertEqual(set(ROUND_STATE_TEXT), set(RoundState))
        self.assertEqual(set(RUN_END_REASON_TEXT), set(RunEndReason))
        for status in RunStatus:
            text: str = run_status_text(status)
            self.assertTrue(text)
            self.assertNotEqual(text, status.value)
            self.assertTrue(any("\u4e00" <= ch <= "\u9fff" for ch in text), text)
        for state in SessionState:
            text = session_state_text(state)
            self.assertTrue(text)
            self.assertNotEqual(text, state.value)
            self.assertTrue(any("\u4e00" <= ch <= "\u9fff" for ch in text), text)
        for state in RoundState:
            text = round_state_text(state)
            self.assertTrue(text)
            self.assertNotEqual(text, state.value)
            self.assertTrue(any("\u4e00" <= ch <= "\u9fff" for ch in text), text)
        self.assertEqual(run_end_reason_text(RunEndReason.NONE), "—")
        seen: set[str] = set()
        for reason in RunEndReason:
            text = run_end_reason_text(reason)
            self.assertTrue(text)
            if reason is not RunEndReason.NONE:
                self.assertNotEqual(text, reason.value)
                self.assertTrue(any("\u4e00" <= ch <= "\u9fff" for ch in text), text)
                seen.add(text)
        self.assertEqual(len(seen), len(RunEndReason) - 1)  # 各原因中文文案不重复
        # phase 同时承载 SessionState 与 RoundState 中文。
        self.assertEqual(
            describe_phase(SessionState.IN_GAME, RoundState.BIDDING),
            "对局中 · 出价决策",
        )
        self.assertEqual(describe_phase(SessionState.STOPPED, None), "已停止")
        # 终端状态经真实 UI 映射。
        page: AutoAuctionPage = self.page
        terminal_cases: tuple[tuple[RunStatus, SessionState, RunEndReason, str], ...] = (
            (RunStatus.COMPLETED, SessionState.COMPLETED, RunEndReason.MAX_GAMES_REACHED, "已完成"),
            (RunStatus.STOPPED, SessionState.STOPPED, RunEndReason.USER_STOPPED, "已停止"),
            (
                RunStatus.STOPPED,
                SessionState.STOPPED,
                RunEndReason.USER_STOPPED_ACTIVE_ROUND,
                "已停止",
            ),
            (
                RunStatus.BLOCKED,
                SessionState.BLOCKED,
                RunEndReason.PENDING_ACTIONS_BLOCKED,
                "已阻断",
            ),
            (RunStatus.FAILED, SessionState.FAILED, RunEndReason.BID_NOT_CONFIRMED, "失败"),
        )
        for status, session, reason, expected_status in terminal_cases:
            with self.subTest(status=status.value, reason=reason.value):
                page.set_run_feedback(
                    make_snapshot(
                        status=status,
                        session_state=session,
                        round_state=None,
                        round_no=0,
                        saved_games=3,
                        end_reason=reason,
                        updated_at=3.0,
                    ),
                    (),
                    None,
                )
                self.assertEqual(page.status_label.text(), expected_status)
                self.assertEqual(page.end_reason_label.text(), run_end_reason_text(reason))
                self.assertEqual(page.phase_label.text(), session_state_text(session))
                self.assertEqual(page.saved_label.text(), "3")
                self.assertEqual(page.round_label.text(), "—")
        # 每个 RunEndReason 都能在结束原因区正确显示。
        for reason in RunEndReason:
            page.set_run_feedback(
                make_snapshot(
                    status=RunStatus.FAILED,
                    session_state=SessionState.FAILED,
                    round_state=None,
                    round_no=0,
                    end_reason=reason,
                    updated_at=4.0,
                ),
                (),
                None,
            )
            self.assertEqual(page.end_reason_label.text(), run_end_reason_text(reason))

    def test_set_form_error_shows_clears_multiline_and_is_not_modal(self) -> None:
        page: AutoAuctionPage = self.page
        self._show_page()
        self.assertEqual(page.error_label.text(), "")
        message: str = "无法开始：概率不合法\n" + "详细原因：" + "字段错误。" * 60
        page.set_form_error(message)
        self._pump(2)
        self.assertEqual(page.error_label.text(), message.strip())
        self.assertTrue(page.error_label.isVisible())
        self.assertTrue(page.error_label.wordWrap())
        self.assertEqual(page.status_label.text(), "待机")
        self.assertEqual(page.status_label.text(), IDLE_STATUS)
        self.assertIsNone(QApplication.activeModalWidget())
        self.assertEqual(page.findChildren(QMessageBox), [])
        self.assertEqual(page.scroll_area.horizontalScrollBar().maximum(), 0)
        # 清除：文本置空，状态不受影响。
        page.set_form_error(None)
        self.assertEqual(page.error_label.text(), "")
        self.assertTrue(page.error_label.isHidden())
        page.set_form_error("   ")
        self.assertEqual(page.error_label.text(), "")
        self.assertTrue(page.error_label.isHidden())
        # 运行期间可继续设置/清除错误文本（不改运行状态）。
        page.set_running_state(True)
        page.set_run_feedback(snapshot=None, events=(), error="")
        page.set_form_error("运行期间的提示")
        self.assertEqual(page.error_label.text(), "运行期间的提示")
        self.assertEqual(page.status_label.text(), "运行中")
        page.set_form_error(None)
        self.assertEqual(page.error_label.text(), "")
        self.assertTrue(page.error_label.isHidden())
        self.assertEqual(page.status_label.text(), "运行中")

    def test_explicit_feedback_error_semantics_none_keeps_empty_clears(self) -> None:
        page: AutoAuctionPage = self.page
        page.set_running_state(True)
        page.set_run_feedback(snapshot=None, events=(), error="")
        running: RunSnapshot = make_snapshot()
        page.set_run_feedback(running, (make_event(1, "开始决策"),), "显式错误：运行期异常")
        self.assertEqual(page.error_label.text(), "显式错误：运行期异常")
        self.assertEqual(page.status_label.text(), "失败")
        # error=None：不清空先前错误；错误仍生效，后续轮询不会悄悄恢复“运行中”。
        page.set_run_feedback(running, (), None)
        self.assertEqual(page.error_label.text(), "显式错误：运行期异常")
        self.assertEqual(page.status_label.text(), "失败")
        # 阶段/回合仍来自快照，便于定位。
        self.assertEqual(page.phase_label.text(), "对局中 · 出价决策")
        self.assertEqual(page.round_label.text(), "R1")
        # 显式空串：明确清除错误并恢复状态。
        page.set_run_feedback(running, (), "")
        self.assertEqual(page.error_label.text(), "")
        self.assertEqual(page.status_label.text(), "运行中")
        # 终态后再传显式错误：状态按终态显示，错误文本保留。
        terminal: RunSnapshot = make_snapshot(
            status=RunStatus.FAILED,
            session_state=SessionState.FAILED,
            round_state=None,
            round_no=1,
            end_reason=RunEndReason.BID_NOT_CONFIRMED,
            updated_at=3.0,
        )
        page.set_run_feedback(terminal, (), "出价未被确认")
        self.assertEqual(page.status_label.text(), "失败")
        self.assertEqual(page.end_reason_label.text(), "出价未确认")
        self.assertEqual(page.error_label.text(), "出价未被确认")
        page.set_run_feedback(terminal, (), None)
        self.assertEqual(page.error_label.text(), "出价未被确认")
        page.set_form_error(None)
        self.assertEqual(page.error_label.text(), "")
        self.assertEqual(page.status_label.text(), "失败")
        self.assertEqual(page.end_reason_label.text(), "出价未确认")

    def test_error_event_is_used_only_without_explicit_error(self) -> None:
        page: AutoAuctionPage = self.page
        self._select_role()
        page.set_running_state(True)
        page.set_run_feedback(snapshot=None, events=(), error="")
        running: RunSnapshot = make_snapshot()
        page.set_run_feedback(
            running,
            (
                make_event(1, "轻微警告", kind=EventKind.WARNING),
                make_event(2, "事件错误：观察超时", kind=EventKind.ERROR),
            ),
            None,
        )
        self.assertEqual(page.error_label.text(), "事件错误：观察超时")
        self.assertEqual(page.last_event_label.text(), "事件错误：观察超时")
        # 仅事件错误、未显式传 error：不改写运行状态（状态仍由快照决定）。
        self.assertEqual(page.status_label.text(), "运行中")
        # 显式 error 覆盖事件错误。
        page.set_run_feedback(
            running,
            (make_event(3, "事件错误：不应覆盖显式错误", kind=EventKind.ERROR),),
            "显式错误优先",
        )
        self.assertEqual(page.error_label.text(), "显式错误优先")
        # error="" 明确清除（包括事件错误）。
        page.set_run_feedback(running, (), "")
        self.assertEqual(page.error_label.text(), "")
        # 后续 error=None 且无 ERROR 事件：不重新引入旧事件错误。
        page.set_run_feedback(
            running, (make_event(4, "正常事件"),), None
        )
        self.assertEqual(page.error_label.text(), "")
        self.assertEqual(page.last_event_label.text(), "正常事件")

    def test_snapshot_none_with_error_clears_stale_snapshot_and_shows_failure(self) -> None:
        page: AutoAuctionPage = self.page
        # 空闲时直接带 error：启动失败（不改“待机” -> 明确失败态）。
        page.set_run_feedback(snapshot=None, events=(), error="配置装配失败")
        self.assertEqual(page.status_label.text(), "启动失败")
        self.assertEqual(page.error_label.text(), "配置装配失败")
        self.assertEqual(page.phase_label.text(), "—")
        self.assertEqual(page.round_label.text(), "—")
        self.assertEqual(page.saved_label.text(), "0")
        self.assertEqual(page.end_reason_label.text(), "—")
        page.set_form_error(None)
        self.assertEqual(page.status_label.text(), "待机")
        self.assertEqual(page.error_label.text(), "")
        # 运行中发生轮询失败：状态“失败”，旧快照字段被清空。
        self._select_role()
        page.set_running_state(True)
        page.set_run_feedback(snapshot=None, events=(), error="")
        page.set_run_feedback(
            make_snapshot(round_no=3, saved_games=2), (make_event(1, "R3 决策"),), None
        )
        self.assertEqual(page.saved_label.text(), "2")
        page.set_run_feedback(
            snapshot=None,
            events=(),
            error="读取运行状态失败：RuntimeError: boom",
        )
        self.assertEqual(page.status_label.text(), "失败")
        self.assertEqual(page.error_label.text(), "读取运行状态失败：RuntimeError: boom")
        self.assertEqual(page.phase_label.text(), "—")
        self.assertEqual(page.round_label.text(), "—")
        self.assertEqual(page.saved_label.text(), "0")
        self.assertEqual(page.end_reason_label.text(), "—")
        # 之后解锁：错误与“失败”保留，表单/按钮恢复；清错后回待机。
        page.set_running_state(False)
        self.assertEqual(page.status_label.text(), "失败")
        self.assertEqual(
            page.error_label.text(), "读取运行状态失败：RuntimeError: boom"
        )
        self.assertTrue(page.form_root.isEnabled())
        self.assertTrue(page.start_button.isEnabled())
        page.set_form_error(None)
        self.assertEqual(page.error_label.text(), "")
        self.assertEqual(page.status_label.text(), "待机")

    def test_set_form_error_does_not_change_status_or_clear_it_silently(self) -> None:
        page: AutoAuctionPage = self.page
        terminal: RunSnapshot = make_snapshot(
            status=RunStatus.COMPLETED,
            session_state=SessionState.COMPLETED,
            round_state=None,
            round_no=0,
            saved_games=1,
            end_reason=RunEndReason.MAX_GAMES_REACHED,
            updated_at=5.0,
        )
        page.set_run_feedback(terminal, (), None)
        self.assertEqual(page.status_label.text(), "已完成")
        page.set_form_error("无法开始：请先选择角色")
        self.assertEqual(page.error_label.text(), "无法开始：请先选择角色")
        self.assertEqual(page.status_label.text(), "已完成")
        page.set_form_error(None)
        self.assertEqual(page.error_label.text(), "")
        self.assertEqual(page.status_label.text(), "已完成")

    def test_worker_failure_before_any_snapshot_shows_launch_failure(self) -> None:
        """P6 默认 worker 未接线：终态无快照 + error，应显示“启动失败”并恢复表单。"""
        page: AutoAuctionPage = self.page
        self._select_role()
        page.set_running_state(True)
        page.set_run_feedback(snapshot=None, events=(), error="")
        self.assertEqual(page.status_label.text(), "运行中")
        message: str = "P6 未接线，未向游戏发送任何输入"
        page.set_run_feedback(
            snapshot=None,
            events=(
                make_event(
                    1,
                    message,
                    kind=EventKind.ERROR,
                    session_state=SessionState.BOOT,
                    round_state=None,
                    round_no=0,
                ),
            ),
            error=message,
        )
        self.assertEqual(page.status_label.text(), "启动失败")
        self.assertEqual(page.error_label.text(), message)
        self.assertEqual(page.last_event_label.text(), message)
        self.assertEqual(page.round_label.text(), "—")
        self.assertEqual(page.saved_label.text(), "0")
        page.set_running_state(False)
        self.assertEqual(page.status_label.text(), "启动失败")
        self.assertEqual(page.error_label.text(), message)
        self.assertTrue(page.form_root.isEnabled())
        self.assertTrue(page.start_button.isEnabled())
        # 下一次开始前 MainWindow 调 set_form_error(None)：错误清除、回到待机。
        page.set_form_error(None)
        self.assertEqual(page.error_label.text(), "")
        self.assertEqual(page.status_label.text(), "待机")
        # 已有本轮快照后再发生无快照错误：属于运行中失败，显示“失败”。
        page.set_running_state(True)
        page.set_run_feedback(snapshot=None, events=(), error="")
        page.set_run_feedback(make_snapshot(round_no=1), (), None)
        page.set_run_feedback(None, (), "轮询失败")
        self.assertEqual(page.status_label.text(), "失败")
        self.assertEqual(page.error_label.text(), "轮询失败")

    def test_new_run_transition_clears_previous_terminal_and_errors(self) -> None:
        page: AutoAuctionPage = self.page
        self._select_role()
        page.set_running_state(True)
        page.set_run_feedback(snapshot=None, events=(), error="")
        completed: RunSnapshot = make_snapshot(
            status=RunStatus.COMPLETED,
            session_state=SessionState.COMPLETED,
            round_state=None,
            round_no=6,
            saved_games=4,
            end_reason=RunEndReason.MAX_GAMES_REACHED,
            updated_at=6.0,
        )
        page.set_run_feedback(completed, (make_event(9, "全部完成"),), None)
        page.set_running_state(False)
        self.assertEqual(page.status_label.text(), "已完成")
        self.assertEqual(page.saved_label.text(), "4")
        self.assertEqual(page.last_event_label.text(), "全部完成")
        # 新一次运行开始：旧终态/事件/错误清除，立即显示“运行中”。
        page.set_form_error("上一轮残留错误")
        page.set_running_state(True)
        self.assertEqual(page.status_label.text(), "运行中")
        self.assertEqual(page.phase_label.text(), "—")
        self.assertEqual(page.round_label.text(), "—")
        self.assertEqual(page.saved_label.text(), "0")
        self.assertEqual(page.end_reason_label.text(), "—")
        self.assertEqual(page.last_event_label.text(), NO_EVENT_TEXT)
        self.assertEqual(page.error_label.text(), "")
        # 再来一轮时，若先收到本轮 RUNNING 快照再 set_running_state(True)，保留本轮信息。
        page.set_run_feedback(
            make_snapshot(round_no=2, saved_games=0), (make_event(1, "新一轮 R2"),), None
        )
        page.set_running_state(True)
        self.assertEqual(page.status_label.text(), "运行中")
        self.assertEqual(page.round_label.text(), "R2")
        self.assertEqual(page.last_event_label.text(), "新一轮 R2")

    def test_unlock_without_terminal_snapshot_does_not_show_stale_running(self) -> None:
        page: AutoAuctionPage = self.page
        page.set_running_state(True)
        page.set_run_feedback(snapshot=None, events=(), error="")
        page.set_run_feedback(make_snapshot(round_no=2), (make_event(1, "进行中"),), None)
        self.assertEqual(page.status_label.text(), "运行中")
        # 没有终态快照就解锁：不保留“运行中”假象。
        page.set_running_state(False)
        self.assertEqual(page.status_label.text(), "待机")
        self.assertEqual(page.round_label.text(), "—")
        self.assertTrue(page.start_button.isEnabled())
        # 若已有终态快照，解锁后仍显示终态。
        page.set_running_state(True)
        page.set_run_feedback(
            make_snapshot(
                status=RunStatus.STOPPED,
                session_state=SessionState.STOPPED,
                round_state=None,
                round_no=0,
                end_reason=RunEndReason.USER_STOPPED,
            ),
            (),
            None,
        )
        page.set_running_state(False)
        self.assertEqual(page.status_label.text(), "已停止")
        self.assertEqual(page.end_reason_label.text(), "用户请求停止")

    def test_start_request_handler_simulating_main_window_build_and_run(self) -> None:
        page: AutoAuctionPage = self.page
        attempts: list[str] = []

        def on_start() -> None:
            page.set_form_error(None)
            try:
                draft: RunConfigDraft = page.collect_draft()
                build_run_config(draft, catalog=self.catalog)
            except ConfigBuildError as exc:
                page.set_form_error(f"无法开始：{exc}")
            except ValueError as exc:
                page.set_form_error(f"无法开始：{exc}")
            else:
                attempts.append(draft.assistant.name)
                page.clear_launch_flags()
                page.set_running_state(True)
                page.set_run_feedback(snapshot=None, events=(), error="")

        page.start_requested.connect(on_start)
        # 1) 未选角色 → 页面错误显示中文、仍待机、仍可重试。
        page.start_button.click()
        self._pump(2)
        self.assertEqual(attempts, [])
        self.assertIn("无法开始", page.error_label.text())
        self.assertIn("请先选择角色", page.error_label.text())
        self.assertEqual(page.status_label.text(), "待机")
        self.assertTrue(page.start_button.isEnabled())
        # 2) 选择角色 + 勾选一次性启动确认 → 成功流程（与 MainWindow 顺序一致）。
        self._select_role()
        page.pending_clear_checkbox.setChecked(True)
        page.start_button.click()
        self._pump(2)
        self.assertEqual(attempts, ["ADLER"])
        self.assertFalse(page.pending_clear_confirmed())
        self.assertFalse(page.start_button.isEnabled())
        self.assertTrue(page.stop_button.isEnabled())
        self.assertEqual(page.status_label.text(), "运行中")
        self.assertEqual(page.error_label.text(), "")
        self.assertTrue(page.error_label.isHidden())
        self.assertFalse(page.form_root.isEnabled())
        # 运行中再次点击开始不会产生新信号/新尝试（按钮禁用）。
        page.start_button.click()
        self.assertEqual(attempts, ["ADLER"])
        # 停止 → 停止中 → 终态 → 解锁。
        page.stop_button.click()
        self.assertTrue(page.stop_button.isEnabled())  # handler 只是记录/外部设置
        page.set_running_state(True, stopping=True)
        self.assertEqual(page.status_label.text(), "正在停止…")
        page.set_run_feedback(
            make_snapshot(
                status=RunStatus.STOPPED,
                session_state=SessionState.STOPPED,
                round_state=None,
                round_no=0,
                end_reason=RunEndReason.USER_STOPPED,
            ),
            (),
            None,
        )
        page.set_running_state(False)
        self.assertEqual(page.status_label.text(), "已停止")
        self.assertTrue(page.start_button.isEnabled())
        self.assertTrue(page.form_root.isEnabled())

    def test_keyboard_activation_of_start_and_stop_buttons(self) -> None:
        self._show_page()
        page: AutoAuctionPage = self.page
        started: list[int] = []
        stopped: list[int] = []
        page.start_requested.connect(lambda: started.append(1))
        page.stop_requested.connect(lambda: stopped.append(1))
        page.start_button.setFocus()
        self._pump(2)
        self.assertTrue(page.start_button.hasFocus())
        QTest.keyClick(page.start_button, Qt.Key.Key_Space)
        self._pump(2)
        self.assertEqual(started, [1])
        # 运行中：开始禁用不可触发，停止可聚焦并用空格触发。
        page.set_running_state(True)
        page.start_button.setFocus()
        QTest.keyClick(page.start_button, Qt.Key.Key_Space)
        self._pump(2)
        self.assertEqual(started, [1])
        page.stop_button.setFocus()
        self._pump(2)
        self.assertTrue(page.stop_button.hasFocus())
        QTest.keyClick(page.stop_button, Qt.Key.Key_Space)
        self._pump(2)
        self.assertEqual(stopped, [1])
        # 停止中：停止按钮禁用，空格不触发。
        page.set_running_state(True, stopping=True)
        QTest.keyClick(page.stop_button, Qt.Key.Key_Space)
        self._pump(2)
        self.assertEqual(stopped, [1])
        # 已聚焦的开始/停止按钮在解锁后仍可键盘触发。
        page.set_running_state(False)
        page.start_button.setFocus()
        self._pump(2)
        QTest.keyClick(page.start_button, Qt.Key.Key_Space)
        self._pump(2)
        self.assertEqual(started, [1, 1])


if __name__ == "__main__":
    unittest.main()
