"""P6 自动拍卖页 offscreen UI 自动化测试。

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
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QScrollBar,
    QSpinBox,
    QTabWidget,
    QToolButton,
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
    OrderedInstrumentList,
    RoundPolicyPanel,
)
from tests.auto_ui_test_helpers import make_event, make_snapshot

_W = TypeVar("_W", bound=QObject)

_MODE_TEXT: dict[InstrumentPolicyMode, str] = {
    InstrumentPolicyMode.NONE: "不使用道具",
    InstrumentPolicyMode.DIRECT: "直接按顺序使用",
    InstrumentPolicyMode.CONDITIONAL: "条件使用",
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

_ADVANCED_SPIN_NAMES: tuple[str, ...] = (
    "bidding_exit_small_grid_max_spin",
    "bidding_exit_low_mean_max_spin",
    "bidding_exit_street_premium_spin",
    "bidding_exit_unknown_ratio_spin",
    "bidding_dark_percentage_r1_spin",
    "bidding_dark_percentage_r2_spin",
    "bidding_dark_percentage_r3_spin",
    "bidding_dark_percentage_r4_spin",
    "bidding_dark_percentage_r5_spin",
    "bidding_dark_percentage_r6_spin",
    "bidding_opening_h_ratio_1_spin",
    "bidding_opening_h_ratio_2_spin",
    "bidding_opening_h_ratio_3_spin",
    "bidding_opening_h_probability_1_spin",
    "bidding_opening_h_probability_2_spin",
    "bidding_opening_h_probability_3_spin",
    "bidding_opponent_scenario_probability_1_spin",
    "bidding_opponent_scenario_probability_2_spin",
    "bidding_opponent_scenario_probability_3_spin",
    "bidding_first_raise_ratio_spin",
    "bidding_high_extra_raise_ratio_spin",
    "bidding_trend_weight_spin",
)

_ADVANCED_FIELD_NAMES: tuple[str, ...] = (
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

    def _label(self, name: str) -> QLabel:
        return self._child(QLabel, name)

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
        for index in range(combo.count()):
            if strategy.name in combo.itemText(index):
                combo.setCurrentIndex(index)
                return
        self.fail(f"退出策略下拉缺少 {strategy.name}")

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
# 构造、默认值、命名与帮助文本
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
        self.assertEqual(page.error_label.text(), "")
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
            "bidding_model_combo",
            "bidding_description_label",
            "budget_ratio_spin",
            "budget_offset_spin",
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
            "round_tabs",
            "section_basic_toggle",
            "section_models_toggle",
            "section_bidding_advanced_toggle",
            "section_budget_toggle",
            "section_exit_toggle",
            "section_instruments_toggle",
            "section_launch_toggle",
            "bidding_help_label",
            "budget_formula_label",
            "special_budget_help_label",
            "condition_help_label",
            "exit_help_label",
            "report_help_label",
            "pending_clear_help_label",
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
        for name in _ADVANCED_SPIN_NAMES:
            with self.subTest(advanced=name):
                self.assertIsNotNone(self.page.findChild(QAbstractSpinBox, name))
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
        # 条件行默认不启用，因此没有 R6 道具页（tabs 另行断言）。
        self.assertEqual(
            [
                self.page.round_tabs.tabText(index)
                for index in range(self.page.round_tabs.count())
            ],
            ["R1 道具策略", "R2 道具策略", "R3 道具策略", "R4 道具策略", "R5 道具策略"],
        )

    def test_choice_options_and_initial_selection(self) -> None:
        page: AutoAuctionPage = self.page
        self.assertEqual(
            self._texts(page.venue_combo), [venue.value for venue in Venue]
        )
        self.assertEqual(page.venue_combo.currentIndex(), 0)
        self.assertEqual(self._texts(page.instrument_group_combo),
                         [group.value for group in InstrumentGroup])
        self.assertEqual(page.instrument_group_combo.currentIndex(), 0)
        self.assertEqual(self._texts(page.exit_strategy_combo), [
            "始终不退出（NEVER）",
            "信任模型建议（MODEL_SUGGESTION）",
            "每回合系统估价阈值（THRESHOLD_PER_ROUND）",
        ])
        self.assertEqual(page.exit_strategy_combo.currentIndex(), 0)
        self.assertEqual(page.assistant_combo.itemText(0), "请选择角色…")
        expected_roles: list[str] = [
            role.value for role in AssistantRole if role is not AssistantRole.UNKNOWN
        ]
        self.assertEqual(self._texts(page.assistant_combo), ["请选择角色…"] + expected_roles)
        self.assertEqual(page.assistant_combo.currentIndex(), 0)
        self.assertNotIn("未知", self._texts(page.assistant_combo))
        self.assertNotIn("请选择角色…", expected_roles)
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
        self.assertEqual(
            self.catalog.bidding_models[0].model_id,
            page.bidding_model_combo.currentText().split()[-1],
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
        # 核对清单顺序说明与帮助文案语义。
        help_text: str = self._label("special_budget_help_label").text()
        for keyword in ("自定义关注清单", "不是", "大红件", "≥ 500 万", "超级存储盘", "逐件累加"):
            self.assertIn(keyword, help_text)
        for name in expected_names.values():
            self.assertIn(name, help_text)

    def test_advanced_defaults_come_from_catalog_default_settings(self) -> None:
        page: AutoAuctionPage = self.page
        default_model: BiddingModelInfo = self.catalog.bidding_models[0]
        expected: BiddingSettingsDraft = BiddingSettingsDraft.from_settings(default_model.default_settings)
        draft: RunConfigDraft = self._build_draft_after_role()
        self.assertEqual(draft.bidding_settings, expected)
        self.assertEqual(
            build_bidding_settings(draft.bidding_settings),
            default_model.default_settings,
        )
        self.assertEqual(
            tuple(spin.value() for spin in page.dark_bid_percentage_spins),
            default_model.default_settings.dark_bid_percentages,
        )
        self.assertEqual(len(page.dark_bid_percentage_spins), 6)
        self.assertEqual(len(page.opening_h_ratio_spins), 3)
        self.assertEqual(len(page.opening_h_probability_spins), 3)
        self.assertEqual(len(page.opponent_scenario_probability_spins), 3)
        # 高级参数默认折叠，但控件与默认值仍在（offscreen 下可访问/读取）。
        self.assertFalse(page.sections["bidding_advanced"].is_expanded())
        self.assertTrue(page.sections["bidding_advanced"].content.isHidden())
        self.assertEqual(page.bidding_exit_small_grid_max_spin.value(), expected.exit_small_grid_max)
        self.assertAlmostEqual(
            page.bidding_exit_unknown_ratio_spin.value(), expected.exit_unknown_ratio
        )
        self.assertAlmostEqual(
            page.bidding_trend_weight_spin.value(), expected.trend_weight
        )
        toggle: QToolButton = self._child(
            QToolButton, "section_bidding_advanced_toggle"
        )
        self.assertTrue(toggle.isCheckable())
        self.assertNotEqual(toggle.focusPolicy(), Qt.FocusPolicy.NoFocus)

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
            self.assertIn(f"R{index + 1}", tabs.tabText(index))
            self.assertIs(tabs.widget(index), page.round_panels[index])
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
        for index, spin in enumerate(page.exit_threshold_spins, start=1):
            self.assertEqual(spin.objectName(), f"exit_threshold_r{index}")
            self.assertEqual((spin.minimum(), spin.maximum()), (0, 50_000_000))
            self.assertEqual(spin.value(), 0)
        # 高级参数范围：整数/概率/比例/阈值。
        self.assertEqual(
            (page.bidding_exit_small_grid_max_spin.minimum(),
             page.bidding_exit_small_grid_max_spin.maximum()),
            (0, 10_000_000),
        )
        for spin in page.dark_bid_percentage_spins:
            self.assertEqual((spin.minimum(), spin.maximum()), (1, 100))
            self.assertTrue(spin.suffix().strip() == "%")
        for spin in page.opening_h_ratio_spins:
            self.assertEqual((spin.minimum(), spin.maximum()), (0.0, 100.0))
        for spin in (
            *page.opening_h_probability_spins,
            *page.opponent_scenario_probability_spins,
        ):
            self.assertGreater(spin.minimum(), 0.0)
            self.assertEqual(spin.maximum(), 1.0)
        unknown: QDoubleSpinBox = page.bidding_exit_unknown_ratio_spin
        self.assertEqual((unknown.minimum(), unknown.maximum()), (0.0, 1.0))
        for spin in (
            page.bidding_first_raise_ratio_spin,
            page.bidding_high_extra_raise_ratio_spin,
            page.bidding_trend_weight_spin,
        ):
            self.assertEqual(spin.minimum(), 0.0)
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

    def test_help_texts_cover_key_semantics_and_current_total_cells_wording(self) -> None:
        budget: str = self._label("budget_formula_label").text()
        for keyword in (
            "预估价",
            "均值 mean",
            "总价值分布",
            "预算上限",
            "max(1, floor(mean + mean × budget_ratio + 出价修正值 + Σ 特别关注藏品预算))",
            "12.5 → 0.125",
            "不等于当前资产",
            "安全门",
            # P2 实际：原值超过可用资产 → 显式截断并记录警告后继续提交；
            # 只有资产为 0 或无法确认时才拒绝出价并停止。
            "模型原值超过可用资产时",
            "显式截断为可用资产额",
            "clamped_by_assets",
            "记录警告",
            "继续提交",
            "资产为 0 或无法确认时才拒绝出价并停止",
            "不会交给游戏自动截断",
        ):
            self.assertIn(keyword, budget)
        # 不能再声称“可用资产不足（未达原值）就停止/报告”。
        self.assertNotIn("可用资产不足", budget)
        self.assertNotIn("停止并报告", budget)
        self.assertNotIn("不会把未经确认的金额交给游戏截断", budget)
        self.assertIn("12.5", self._label("budget_ratio_help_label").text())
        self.assertIn("0.125", self._label("budget_ratio_help_label").text())

        condition: str = self._label("condition_help_label").text()
        for keyword in (
            "上一已完成回合的最终快照",
            "R1 没有上一回合",
            "直接不满足",
            "不能用当前估算去猜",
            "阈值 0 = 不设限",
            "严格“大于”",
            "TotalCells",
            "estimate_total_cells",
            "公共末件",
            "total_cells_precise",
            "全部不选也等于不限制",
            "恒真",
            "任一满足",
            "中枢记录",
            # “不限制”勾选时具体项禁用：用户须先取消通配，再勾具体项。
            "勾选“不限制”会清空并禁用具体项",
            "若要选具体项，请先取消“不限制”再勾选",
            # 空条件/空行恒真仅 R2 起；R1 无上一回合，一律不满足。
            "R2 起，没有任何启用条件时，条件整体视为成立（走主选）",
            "R2 起，启用但所有字段都未设置的行恒真",
            "R1 没有上一回合，条件策略一律不满足",
            "不会因空条件或空行而成立",
        ):
            self.assertIn(keyword, condition)
        # P2 现行口径：不再声称已删除的 grid_total_estimate 字段。
        self.assertNotIn("grid_total_estimate", condition)
        self.assertNotIn("EstimationModelOutput", condition)
        self.assertIn("estimate_total_cells", condition)
        # 旧文案（无条件恒真/自动取消通配）不得残留。
        self.assertNotIn("勾选具体项会自动取消“不限制”", condition)
        self.assertNotIn("· 没有任何启用条件时，条件整体视为成立", condition)
        self.assertNotIn("· 启用但所有字段都未设置的行恒真", condition)
        # 条件行类 docstring 同步为“先取消不限制再勾选”（保留程序性反选实现）。
        row_doc: str = ConditionRowWidget.__doc__ or ""
        self.assertIn("若要选具体项，请先取消“不限制”再勾选", row_doc)
        self.assertNotIn("勾选具体项时会自动取消", row_doc)
        # 每个回合的内联条件帮助同步限定 R2 起，并明确 R1 一律不满足。
        for round_no in range(1, 6):
            with self.subTest(inline_condition_help=round_no):
                inline: str = self._label(
                    f"r{round_no}_combinator_help_label"
                ).text()
                self.assertIn("R2 起，没有任何启用条件时视为条件成立", inline)
                self.assertIn("恒真（仅 R2 起）", inline)
                self.assertIn("R1 没有上一回合，条件策略一律不满足", inline)
                self.assertIn("无论是否启用条件", inline)
                self.assertNotIn("。没有任何启用条件时视为条件成立", inline)
                self.assertNotIn("行恒真，在“任一满足”下", inline)

        exit_help: str = self._label("exit_help_label").text()
        for keyword in (
            "严格小于",
            "阈值 0 = 不设限",
            "system_estimate = 0",
            "未知",
            "不触发退出",
            "信任模型建议",
            "suggest_exit",
            "天黑了",
            "R1",
            "仅在本策略下",
            "本回合出价提交前",
        ):
            self.assertIn(keyword, exit_help)
        self.assertIn("严格小于", self._label("exit_threshold_help_label").text())

        report: str = self._label("report_help_label").text()
        for keyword in (
            "举报界面",
            "等级 0",
            "已退出",
            "曾出价 0",
            "OR",
            "记住已判退出",
            "耗时",
            "每回合时间预算",
            "时间不足",
            "跳过",
            "不是每回合必做",
            "默认关闭",
        ):
            self.assertIn(keyword, report)

        pending: str = self._label("pending_clear_help_label").text()
        for keyword in (
            "不在",
            "活跃页面",
            "核对",
            "未决动作",
            "一次性",
            "正常运行不要勾选",
            "开始后会自动清空",
            "不会解锁",
        ):
            self.assertIn(keyword, pending)

        basic: str = self._label("basic_help_label").text()
        for keyword in ("程序", "核对", "角色只核对", "不会自动切换", "仪器组"):
            self.assertIn(keyword, basic)
        instruments: str = self._label("instruments_help_label").text()
        for keyword in ("R1~R5", "R6", "no_instrument", "每回合最多使用一件"):
            self.assertIn(keyword, instruments)
        advanced: str = self._label("bidding_help_label").text()
        for keyword in (
            "公共预算",
            "不在此处重复",
            "三档之和必须为 1",
            "非递减",
            "R6",
            "即使某回合",
            "不使用道具",
            "build_run_config",
            "非负",
        ):
            self.assertIn(keyword, advanced)
        self.assertIn("不是公共预算", advanced)
        # 模型说明来自目录（不是页面写死的介绍）。
        valuation: ValuationModelInfo = self.catalog.valuation_models[0]
        valuation_text: str = self._label("valuation_description_label").text()
        self.assertIn(valuation.description, valuation_text)
        self.assertIn(valuation.model_id, valuation_text)
        self.assertIn("预估价", valuation_text)
        self.assertIn("均值 mean", valuation_text)
        bidding: BiddingModelInfo = self.catalog.bidding_models[0]
        bidding_text: str = self._label("bidding_description_label").text()
        self.assertIn(bidding.description, bidding_text)
        self.assertIn("公共预算", bidding_text)

    def test_offscreen_layout_scrolls_without_blank_or_horizontal_overflow(self) -> None:
        self._show_page()
        page: AutoAuctionPage = self.page
        scroll: QScrollArea = page.scroll_area
        self.assertTrue(scroll.isVisible())
        self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
        self.assertGreater(scroll.viewport().height(), 300)
        self.assertTrue(page.status_panel.isVisible())
        self.assertTrue(page.start_button.isVisible())
        self.assertTrue(page.stop_button.isVisible())
        # 帮助文本全宽显示（不再被挤在 QFormLayout 的 field 列）。
        ratio_help: QLabel = self._label("budget_ratio_help_label")
        self.assertGreater(ratio_help.width(), 800)
        self.assertLess(ratio_help.height(), 50)
        self.assertGreaterEqual(page.budget_ratio_spin.width(), 120)
        self.assertGreaterEqual(page.budget_offset_spin.width(), 150)
        self.assertGreaterEqual(page.special_budget_spins[4].width(), 170)
        # 表单末尾没有大段空白：根容器高度与最后可见分组底部基本一致。
        top_keys: tuple[str, ...] = (
            "basic", "models", "budget", "exit", "instruments", "launch"
        )
        visible_sections: list[CollapsibleSection] = [
            page.sections[key] for key in top_keys if not page.sections[key].isHidden()
        ]
        self.assertEqual(len(visible_sections), 6)
        bottom: int = 0
        for section in visible_sections:
            bottom = max(
                bottom,
                section.mapTo(page.form_root, section.rect().bottomLeft()).y(),
            )
        self.assertLessEqual(page.form_root.height() - bottom, 160)
        self.assertLess(page.form_root.height(), 4500)
        # 折叠/滚动后根容器高度应随内容收紧，而不是留下旧空白。
        page.sections["bidding_advanced"].set_expanded(True)
        self._pump(4)
        self.assertGreater(page.form_root.height(), 2500)
        bottom_expanded: int = 0
        for section in visible_sections:
            bottom_expanded = max(
                bottom_expanded,
                section.mapTo(page.form_root, section.rect().bottomLeft()).y(),
            )
        self.assertLessEqual(page.form_root.height() - bottom_expanded, 160)
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)

    def test_collapsible_section_toggle_keeps_values_and_is_keyboard_focusable(self) -> None:
        self._show_page()
        page: AutoAuctionPage = self.page
        advanced: CollapsibleSection = page.sections["bidding_advanced"]
        toggle: QToolButton = self._child(
            QToolButton, "section_bidding_advanced_toggle"
        )
        self.assertTrue(toggle.isCheckable())
        self.assertNotEqual(toggle.focusPolicy(), Qt.FocusPolicy.NoFocus)
        self.assertFalse(advanced.is_expanded())
        self.assertTrue(advanced.content.isHidden())
        toggle.click()
        self._pump(4)
        self.assertTrue(advanced.is_expanded())
        self.assertTrue(advanced.content.isVisible())
        spin: QDoubleSpinBox = page.bidding_trend_weight_spin
        self.assertTrue(spin.isVisible())
        spin.setValue(0.75)
        self._select_role()
        self.assertEqual(self._draft().bidding_settings.trend_weight, 0.75)
        toggle.click()
        self._pump(4)
        self.assertFalse(advanced.is_expanded())
        self.assertTrue(advanced.content.isHidden())
        self.assertFalse(spin.isVisible())
        self.assertEqual(spin.value(), 0.75)
        # 收起后仍按控件值收集，不丢配置。
        self.assertEqual(self._draft().bidding_settings.trend_weight, 0.75)
        # 键盘（空格）也能展开。
        toggle.setFocus()
        self._pump()
        QTest.keyClick(toggle, Qt.Key.Key_Space)
        self._pump(4)
        self.assertTrue(advanced.is_expanded())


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
        self.assertIn("不会自动切换", message)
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
        self.assertEqual(draft.max_games, 0)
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
        self.assertEqual(config.max_games, 0)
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
        self.assertEqual(self._label("valuation_description_label").text().count(conservative.description), 1)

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
        # 12.5 的示例在帮助里明确写出。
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

    def test_all_eleven_advanced_fields_map_with_exact_types(self) -> None:
        page: AutoAuctionPage = self.page
        self._select_role()
        page.bidding_exit_small_grid_max_spin.setValue(123)
        page.bidding_exit_low_mean_max_spin.setValue(900_000)
        page.bidding_exit_street_premium_spin.setValue(600_000)
        page.bidding_exit_unknown_ratio_spin.setValue(0.25)
        dark: tuple[int, ...] = (60, 70, 85, 96, 99, 100)
        for spin, value in zip(page.dark_bid_percentage_spins, dark, strict=True):
            spin.setValue(value)
        ratios: tuple[float, ...] = (0.25, 0.35, 0.50)
        for spin, value in zip(page.opening_h_ratio_spins, ratios, strict=True):
            spin.setValue(value)
        opening_probs: tuple[float, ...] = (0.25, 0.50, 0.25)
        for spin, value in zip(page.opening_h_probability_spins, opening_probs, strict=True):
            spin.setValue(value)
        opponent_probs: tuple[float, ...] = (0.40, 0.35, 0.25)
        for spin, value in zip(
            page.opponent_scenario_probability_spins, opponent_probs, strict=True
        ):
            spin.setValue(value)
        page.bidding_first_raise_ratio_spin.setValue(0.08)
        page.bidding_high_extra_raise_ratio_spin.setValue(0.15)
        page.bidding_trend_weight_spin.setValue(0.75)

        draft: RunConfigDraft = self._draft()
        settings: BiddingSettingsDraft = draft.bidding_settings
        self.assertEqual(
            settings,
            BiddingSettingsDraft(
                exit_small_grid_max=123,
                exit_low_mean_max=900_000,
                exit_street_premium=600_000,
                exit_unknown_ratio=0.25,
                dark_bid_percentages=dark,
                opening_h_ratios=ratios,
                opening_h_probabilities=opening_probs,
                opponent_scenario_probabilities=opponent_probs,
                first_raise_ratio=0.08,
                high_extra_raise_ratio=0.15,
                trend_weight=0.75,
            ),
        )
        # 严格类型：int 字段是 int，float 字段是 float，元组字段是 tuple。
        for name in ("exit_small_grid_max", "exit_low_mean_max", "exit_street_premium"):
            value = getattr(settings, name)
            self.assertIs(type(value), int, name)
        for name in (
            "exit_unknown_ratio",
            "first_raise_ratio",
            "high_extra_raise_ratio",
            "trend_weight",
        ):
            value = getattr(settings, name)
            self.assertIs(type(value), float, name)
        self.assertIsInstance(settings.dark_bid_percentages, tuple)
        self.assertTrue(all(type(value) is int for value in settings.dark_bid_percentages))
        for name in (
            "opening_h_ratios",
            "opening_h_probabilities",
            "opponent_scenario_probabilities",
        ):
            values: tuple[float, ...] = getattr(settings, name)
            self.assertIsInstance(values, tuple, name)
            self.assertTrue(all(type(value) is float for value in values), name)
        # 全量设置经 builder 后与 SimpleLinearSettings 一致。
        expected_settings: SimpleLinearSettings = SimpleLinearSettings(
            exit_small_grid_max=123,
            exit_low_mean_max=900_000,
            exit_street_premium=600_000,
            exit_unknown_ratio=0.25,
            dark_bid_percentages=dark,
            opening_h_ratios=ratios,
            opening_h_probabilities=opening_probs,
            opponent_scenario_probabilities=opponent_probs,
            first_raise_ratio=0.08,
            high_extra_raise_ratio=0.15,
            trend_weight=0.75,
        )
        self.assertEqual(build_bidding_settings(settings), expected_settings)
        built: BuiltRun = self._build()
        self.assertEqual(
            built.config.bidding_model_id, self.catalog.bidding_models[0].model_id
        )
        self.assertEqual(
            built.assembly.bidding_model.config_snapshot().model_id,
            built.config.bidding_model_id,
        )
        # 模型快照来自实际设置（不是新建默认值）。
        snapshot: ModelSnapshot = built.assembly.bidding_snapshot
        parameter_names: set[str] = {parameter.name for parameter in snapshot.parameters}
        self.assertTrue(set(_ADVANCED_FIELD_NAMES).issubset(parameter_names))

    def test_invalid_probability_sum_is_not_normalized_and_builder_reports_it(self) -> None:
        page: AutoAuctionPage = self.page
        self._select_role()
        for spin, value in zip(
            page.opening_h_probability_spins, (0.50, 0.30, 0.30), strict=True
        ):
            spin.setValue(value)
        draft: RunConfigDraft = self._draft()
        self.assertEqual(draft.bidding_settings.opening_h_probabilities, (0.50, 0.30, 0.30))
        with self.assertRaises(ConfigBuildError) as caught:
            build_run_config(draft, catalog=self.catalog)
        fields: list[str] = self._error_fields(caught.exception)
        self.assertIn("opening_h_probabilities", fields)
        message: str = str(caught.exception)
        self.assertIn("三档概率之和必须为 1", message)
        self.assertIn("1.1", message)
        # 收集本身不会把非法概率“修好”。
        self.assertEqual(self._draft().bidding_settings.opening_h_probabilities, (0.50, 0.30, 0.30))
        # 另一组概率：各档合法但和不为 1。
        for spin, value in zip(
            page.opening_h_probability_spins, (0.30, 0.45, 0.25), strict=True
        ):
            spin.setValue(value)
        for spin, value in zip(
            page.opponent_scenario_probability_spins, (0.50, 0.30, 0.30), strict=True
        ):
            spin.setValue(value)
        draft = self._draft()
        self.assertEqual(
            draft.bidding_settings.opponent_scenario_probabilities, (0.50, 0.30, 0.30)
        )
        with self.assertRaises(ConfigBuildError) as caught2:
            build_run_config(draft, catalog=self.catalog)
        self.assertIn("opponent_scenario_probabilities", self._error_fields(caught2.exception))
        self.assertIn("三档概率之和必须为 1", str(caught2.exception))

    def test_invalid_ratio_order_is_not_normalized_and_builder_reports_it(self) -> None:
        page: AutoAuctionPage = self.page
        self._select_role()
        for spin, value in zip(
            page.opening_h_ratio_spins, (0.45, 0.30, 0.20), strict=True
        ):
            spin.setValue(value)
        draft: RunConfigDraft = self._draft()
        self.assertEqual(draft.bidding_settings.opening_h_ratios, (0.45, 0.30, 0.20))
        with self.assertRaises(ConfigBuildError) as caught:
            build_run_config(draft, catalog=self.catalog)
        self.assertIn("opening_h_ratios", self._error_fields(caught.exception))
        self.assertIn("非递减", str(caught.exception))
        self.assertEqual(
            self._draft().bidding_settings.opening_h_ratios, (0.45, 0.30, 0.20)
        )
        # 恢复非递减后构建成功。
        for spin, value in zip(
            page.opening_h_ratio_spins, (0.20, 0.30, 0.45), strict=True
        ):
            spin.setValue(value)
        self._build()

    def test_crafted_invalid_advanced_values_get_field_messages_from_builder(self) -> None:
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
                bad_draft: RunConfigDraft = dataclasses.replace(valid, bidding_settings=settings)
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
        page.report_check_checkbox.setChecked(True)
        # 故意保留一个非法概率和：collect 不能静默修正。
        for spin, value in zip(
            page.opening_h_probability_spins, (0.50, 0.30, 0.30), strict=True
        ):
            spin.setValue(value)
        before_values: tuple[str, ...] = self._control_fingerprint()
        first: RunConfigDraft = self._draft()
        second: RunConfigDraft = self._draft()
        self.assertEqual(first, second)
        self.assertEqual(first.bidding_settings.opening_h_probabilities, (0.50, 0.30, 0.30))
        after_values: tuple[str, ...] = self._control_fingerprint()
        self.assertEqual(before_values, after_values)
        self.assertEqual(page.exit_strategy_combo.currentIndex(), 0)
        self.assertRaises(
            ConfigBuildError, build_run_config, first, catalog=self.catalog
        )

    def _control_fingerprint(self) -> tuple[str, ...]:
        """收集前后控件值指纹（字符串化，避免混合值类型容器）。"""
        page: AutoAuctionPage = self.page
        p1: RoundPolicyPanel = self._panel(1)
        values: tuple[str, ...] = (
            str(page.budget_ratio_spin.value()),
            str(page.budget_offset_spin.value()),
            str(page.special_budget_spins[4].value()),
            str(tuple(spin.value() for spin in page.opening_h_probability_spins)),
            str(p1.mode_combo.currentIndex()),
            str(p1.primary_list.checked_ids()),
            str(p1.fallback_list.checked_ids()),
            str(p1.condition_rows[0].enable_check.isChecked()),
            str(p1.condition_rows[0].cells_threshold_spin.value()),
            str(page.report_check_checkbox.isChecked()),
            str(page.exit_strategy_combo.currentIndex()),
            str(page.assistant_combo.currentIndex()),
        )
        return values

    def test_public_budget_is_absent_from_advanced_draft_and_widgets(self) -> None:
        page: AutoAuctionPage = self.page
        field_names: tuple[str, ...] = tuple(field.name for field in dataclasses.fields(BiddingSettingsDraft))
        self.assertEqual(field_names, _ADVANCED_FIELD_NAMES)
        self.assertTrue(all("budget" not in name for name in field_names))
        self.assertNotIn("budget_rule", field_names)
        advanced: QWidget = page.sections["bidding_advanced"].content
        spins: list[QAbstractSpinBox] = advanced.findChildren(QAbstractSpinBox)
        self.assertEqual(len(spins), 22)
        for spin in spins:
            self.assertTrue(spin.objectName().startswith("bidding_"), spin.objectName())
            self.assertNotIn("budget", spin.objectName())
        self.assertIsNone(advanced.findChild(QWidget, "budget_ratio_spin"))
        self.assertIsNone(advanced.findChild(QWidget, "budget_offset_spin"))
        for item in page.special_budget_items:
            self.assertIsNone(
                advanced.findChild(QWidget, f"special_budget_{item.item_id}_spin")
            )
        self.assertIsNotNone(page.findChild(QWidget, "budget_ratio_spin"))
        self.assertIsNotNone(page.findChild(QWidget, "budget_offset_spin"))
        draft: RunConfigDraft = self._build_draft_after_role()
        self.assertFalse(hasattr(draft.bidding_settings, "budget_ratio"))
        self.assertFalse(hasattr(draft.bidding_settings, "budget_offset"))
        self.assertFalse(hasattr(draft.bidding_settings, "special_item_budgets"))

    def _build_draft_after_role(self) -> RunConfigDraft:
        self._select_role()
        return self._draft()

    def test_model_combos_use_catalog_and_descriptions_update(self) -> None:
        page: AutoAuctionPage = self.page
        valuation: ValuationModelInfo = self.catalog.valuation_models[0]
        initial: str = page.valuation_description_label.text()
        self.assertIn(valuation.description, initial)
        self.assertIn(valuation.model_id, initial)
        default_option: ValuationConfigOption = self.catalog.valuation_config(
            valuation.model_id, valuation.default_config_name
        )
        for option in valuation.configs:
            if option.is_default:
                self.assertIn(option.description, initial)
        self.assertIn(default_option.description, initial)
        self.assertIn(default_option.display_name, initial)
        self.assertIn("报告统计口径", initial)
        self.assertIn(
            f"quantile={default_option.config.report.quantile:g}", initial
        )
        self.assertIn(
            f"校准版本：{default_option.config.prior.calibration_version}", initial
        )
        self.assertIn("均值 mean", initial)
        # 切换配置档：说明、统计口径与校准版本随目录配置更新。
        aggressive: ValuationConfigOption = self.catalog.valuation_config(valuation.model_id, "aggressive")
        index: int = page.valuation_config_combo.findText(aggressive.display_name)
        self.assertGreaterEqual(index, 0)
        page.valuation_config_combo.setCurrentIndex(index)
        updated: str = page.valuation_description_label.text()
        self.assertIn(aggressive.description, updated)
        self.assertIn(aggressive.display_name, updated)
        self.assertIn("分位数 quantile", updated)
        self.assertIn(f"quantile={aggressive.config.report.quantile:g}", updated)
        self.assertIn(
            f"校准版本：{aggressive.config.prior.calibration_version}", updated
        )
        self.assertNotIn(default_option.description, updated)
        self.assertIn("预估价", updated)
        # 切回默认档。
        page.valuation_config_combo.setCurrentIndex(
            page.valuation_config_combo.findText(default_option.display_name)
        )
        self.assertIn(default_option.description, page.valuation_description_label.text())
        # 出价模型说明来自目录。
        bidding: BiddingModelInfo = self.catalog.bidding_models[0]
        bidding_text: str = page.bidding_description_label.text()
        self.assertIn(bidding.display_name, bidding_text)
        self.assertIn(bidding.description, bidding_text)
        self.assertIn("公共预算", bidding_text)
        self.assertIn("不在此模型的私有参数内重复配置", bidding_text)

    def test_exit_strategy_threshold_visibility_and_mapping(self) -> None:
        page: AutoAuctionPage = self.page
        self._select_role()
        combo: QComboBox = page.exit_strategy_combo
        container: QWidget = page.exit_threshold_container
        self.assertEqual(combo.currentText(), "始终不退出（NEVER）")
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
        self.assertEqual(self._panel(1).mode_combo.currentText(), "直接按顺序使用")

        # R2 CONDITIONAL + 品质多选 + 总格数阈值，ANY。
        self._panel(2).primary_list.set_checked_ids([InstrumentId.SUPER_APPRAISAL])
        self._select_mode(InstrumentPolicyMode.CONDITIONAL, 2)
        self._panel(2).fallback_list.set_checked_ids([InstrumentId.SUPER_SIZE])
        self._panel(2).combinator_combo.setCurrentIndex(
            self._panel(2).combinator_combo.findText("任一满足（ANY）")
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
        self.assertEqual(self._panel(4).mode_combo.currentText(), "不使用道具")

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

        page.bidding_exit_small_grid_max_spin.setValue(120)
        page.bidding_exit_low_mean_max_spin.setValue(900_000)
        page.bidding_exit_street_premium_spin.setValue(600_000)
        page.bidding_exit_unknown_ratio_spin.setValue(0.20)
        for spin, value in zip(
            page.dark_bid_percentage_spins, (60, 70, 85, 96, 99, 100), strict=True
        ):
            spin.setValue(value)
        for spin, value in zip(
            page.opening_h_ratio_spins, (0.25, 0.35, 0.50), strict=True
        ):
            spin.setValue(value)
        for spin, value in zip(
            page.opening_h_probability_spins, (0.25, 0.50, 0.25), strict=True
        ):
            spin.setValue(value)
        for spin, value in zip(
            page.opponent_scenario_probability_spins, (0.40, 0.35, 0.25), strict=True
        ):
            spin.setValue(value)
        page.bidding_first_raise_ratio_spin.setValue(0.08)
        page.bidding_high_extra_raise_ratio_spin.setValue(0.15)
        page.bidding_trend_weight_spin.setValue(0.75)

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
        self.assertEqual(draft.max_games, 0)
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
        self.assertEqual(config.max_games, 0)
        self.assertEqual(config.required_min_assets, 0)
        self.assertAlmostEqual(config.budget_rule.budget_ratio, -0.125, places=12)
        self.assertEqual(config.budget_rule.budget_offset, 250_000)
        self.assertEqual(
            dict(config.budget_rule.special_item_budget_adjustments),
            {4: 30_000_000, 7: 3_000_000, 1: 10_000_000, 3: 5_000_000},
        )
        self.assertEqual(built.assembly.provenance.valuation_model.config_name, "conservative")
        self.assertEqual(
            build_bidding_settings(draft.bidding_settings),
            SimpleLinearSettings(
                exit_small_grid_max=120,
                exit_low_mean_max=900_000,
                exit_street_premium=600_000,
                exit_unknown_ratio=0.20,
                dark_bid_percentages=(60, 70, 85, 96, 99, 100),
                opening_h_ratios=(0.25, 0.35, 0.50),
                opening_h_probabilities=(0.25, 0.50, 0.25),
                opponent_scenario_probabilities=(0.40, 0.35, 0.25),
                first_raise_ratio=0.08,
                high_extra_raise_ratio=0.15,
                trend_weight=0.75,
            ),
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
        self.assertEqual(panel.mode_combo.currentText(), "不使用道具")
        self.assertFalse(panel.mode_combo.isEnabled())
        self.assertTrue(panel.fallback_container.isHidden())
        self.assertTrue(panel.condition_container.isHidden())
        checkbox: QCheckBox = self._primary_check(_GOLD_TOTAL)
        self.assertTrue(checkbox.isEnabled())
        checkbox.click()
        self.assertEqual(panel.primary_list.checked_ids(), (_GOLD_TOTAL,))
        self.assertEqual(panel.mode_combo.currentText(), "直接按顺序使用")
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
        self.assertEqual(panel.mode_combo.currentText(), "不使用道具")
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
        self.assertEqual(panel.combinator_combo.currentText(), "同时满足（ALL）")
        self.assertIn("不使用道具", panel.fallback_summary_label.text())
        # 不满足时的候补：可配置、有顺序、为空时明确“不使用道具”。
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
        self.assertNotIn("不使用道具", panel.fallback_summary_label.text())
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
            panel.combinator_combo.findText("任一满足（ANY）")
        )
        self.assertIs(
            self._draft().round_instrument_policies[0].combinator,
            ConditionCombinator.ANY,
        )
        self._build()
        panel.combinator_combo.setCurrentIndex(
            panel.combinator_combo.findText("同时满足（ALL）")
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
        self.assertEqual(panel.mode_combo.currentText(), "不使用道具")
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
        self.assertEqual(panel.mode_combo.currentText(), "直接按顺序使用")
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
        self.assertEqual(panel.mode_combo.currentText(), "直接按顺序使用")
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
        self.assertEqual(panel.mode_combo.currentText(), "不使用道具")
        self.assertFalse(panel.mode_combo.isEnabled())
        self.assertTrue(panel.fallback_container.isHidden())
        self.assertTrue(panel.condition_container.isHidden())
        self.assertEqual(self._draft().round_instrument_policies[0], no_instrument())

    def test_selecting_only_fallback_via_api_normalizes_to_conditional(self) -> None:
        self._select_role()
        panel: RoundPolicyPanel = self._panel(1)
        self.assertEqual(panel.mode_combo.currentText(), "不使用道具")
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
        self.assertIn("仪器组已变更", hint_text)
        self.assertIn("已移除不属于新组的道具", hint_text)
        self.assertIn("请核对", hint_text)
        for removed_name in ("金色总额", "金品占格仪器", "2格均价"):
            self.assertIn(removed_name, hint_text)

        # R1：只保留仍在组内的 LARGE_APPRAISAL；顺序/模式正确；旧行控件已摘除。
        self.assertEqual(p1.primary_list.checked_ids(), (_LARGE_APPRAISAL,))
        self.assertEqual(
            self._child(QLabel, "r1_primary_order_LARGE_APPRAISAL").text(), "1."
        )
        self.assertEqual(p1.mode_combo.currentText(), "直接按顺序使用")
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
        self.assertEqual(p4.mode_combo.currentText(), "不使用道具")
        self.assertFalse(p4.mode_combo.isEnabled())
        self.assertTrue(p4.fallback_container.isHidden())
        self.assertTrue(p4.condition_container.isHidden())
        self.assertIsNone(page.findChild(QCheckBox, "r4_primary_check_TWO_CELL_AVERAGE"))
        # R5 未配置仍为 NONE。
        self.assertEqual(self._panel(5).mode_combo.currentText(), "不使用道具")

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

    def test_instrument_group_change_without_removals_still_shows_hint(self) -> None:
        page: AutoAuctionPage = self.page
        self._select_role()
        self._select_group(InstrumentGroup.SUPER_APPRAISAL)
        hint: QLabel = page.group_change_hint_label
        self.assertFalse(hint.isHidden())
        self.assertIn("仪器组已变更", hint.text())
        self.assertIn("未移除", hint.text())
        self.assertIn("请核对", hint.text())
        self.assertEqual(self._draft().round_instrument_policies, (no_instrument(),) * 6)
        self._build()
        # 回到初始组同样有提示；选择仍为空时策略合法。
        self._select_group(_GROUP)
        self.assertIn("仪器组已变更", hint.text())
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

    def test_enabled_empty_condition_row_is_true_from_r2_and_r1_is_documented(self) -> None:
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
        # 启用但全空的行是合法 ConditionRule；恒真只适用于 R2 起，R1 无上一回合
        # 时领域策略整体不满足（由 P2 evaluate_conditions 保证，这里核对帮助口径）。
        self._build()
        help_text: str = self._label("condition_help_label").text()
        self.assertIn("恒真", help_text)
        self.assertIn("任一满足", help_text)
        self.assertIn("请只启用真正需要的行", help_text)
        self.assertIn("默认 3 行全部未启用", help_text)
        self.assertIn("R2 起，启用但所有字段都未设置的行恒真", help_text)
        self.assertIn(
            "R2 起，没有任何启用条件时，条件整体视为成立（走主选）", help_text
        )
        self.assertIn("R1 没有上一回合，条件策略一律不满足", help_text)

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
        # 表单根内全部后代（含 tabs、模型、预算、高级参数、确认勾选）一律禁用。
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
            page.bidding_trend_weight_spin,
            page.bidding_exit_unknown_ratio_spin,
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
            page.bidding_trend_weight_spin,
            self._child(QToolButton, "section_bidding_advanced_toggle"),
        ):
            self.assertTrue(widget.isEnabled(), widget.objectName())
        # 有选道具的 R1：mode 可用，条件联动的启用状态保留。
        self.assertTrue(p1.mode_combo.isEnabled())
        self.assertTrue(p1.condition_rows[0].enable_check.isEnabled())
        self.assertTrue(p1.condition_rows[0].cells_threshold_spin.isEnabled())
        # 未选道具的 R2：mode 仍置灰，失败/恢复不会把置灰联动弄丢。
        self.assertFalse(p2.mode_combo.isEnabled())
        self.assertEqual(p2.mode_combo.currentText(), "不使用道具")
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
                make_event(6, "R3：已使用金色总额", kind=EventKind.ACTION, round_no=3),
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
        page.set_form_error("   ")
        self.assertEqual(page.error_label.text(), "")
        # 运行期间可继续设置/清除错误文本（不改运行状态）。
        page.set_running_state(True)
        page.set_run_feedback(snapshot=None, events=(), error="")
        page.set_form_error("运行期间的提示")
        self.assertEqual(page.error_label.text(), "运行期间的提示")
        self.assertEqual(page.status_label.text(), "运行中")
        page.set_form_error(None)
        self.assertEqual(page.error_label.text(), "")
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
        # 2) 概率和非法 → build_run_config 的字段错误显示出来，仍待机。
        self._select_role()
        for spin, value in zip(
            page.opening_h_probability_spins, (0.50, 0.30, 0.30), strict=True
        ):
            spin.setValue(value)
        page.start_button.click()
        self._pump(2)
        self.assertEqual(attempts, [])
        self.assertIn("无法开始", page.error_label.text())
        self.assertIn("三档概率之和必须为 1", page.error_label.text())
        self.assertEqual(page.status_label.text(), "待机")
        self.assertTrue(page.start_button.isEnabled())
        # 3) 修正后 + 勾选启动确认 → 成功流程（与 MainWindow 顺序一致）。
        for spin, value in zip(
            page.opening_h_probability_spins, (0.30, 0.45, 0.25), strict=True
        ):
            spin.setValue(value)
        page.pending_clear_checkbox.setChecked(True)
        page.start_button.click()
        self._pump(2)
        self.assertEqual(attempts, ["ADLER"])
        self.assertFalse(page.pending_clear_confirmed())
        self.assertFalse(page.start_button.isEnabled())
        self.assertTrue(page.stop_button.isEnabled())
        self.assertEqual(page.status_label.text(), "运行中")
        self.assertEqual(page.error_label.text(), "")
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
