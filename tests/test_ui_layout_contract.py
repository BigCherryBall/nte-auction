"""Auto 页布局约束：紧凑道具行、单行字段组、无溢出与无大段空白。"""

from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QLabel, QSizePolicy, QWidget

from nte_auction.app.model_catalog import ModelCatalog
from nte_auction.ui.auto_auction_page import AutoAuctionPage
from nte_auction.ui.auto_widgets import OrderedInstrumentList
from nte_auction.ui.theme import apply_theme


def _ensure_app() -> QApplication:
    existing: QApplication | None = QApplication.instance()
    if existing is not None:
        return existing
    return QApplication([])


class AutoLayoutContractTests(unittest.TestCase):
    """用当前主题的真实几何验证关系型约束，不绑定脆弱的精确像素。"""

    app: QApplication
    catalog: ModelCatalog

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_app()
        apply_theme(cls.app)
        cls.catalog = ModelCatalog.load_default()

    def setUp(self) -> None:
        self.page = AutoAuctionPage(self.catalog)
        self.page.resize(1440, 930)
        self.page.show()
        self._pump(8)

    def tearDown(self) -> None:
        try:
            self.page.close()
            self.page.deleteLater()
            self._pump(4)
        finally:
            super().tearDown()

    def _pump(self, times: int = 4) -> None:
        for _ in range(times):
            QApplication.processEvents()

    def _center(self, widget: QWidget, root: QWidget | None = None) -> QPoint:
        ancestor = self.page.form_root if root is None else root
        return widget.mapTo(ancestor, QPoint(widget.width() // 2, widget.height() // 2))

    def _assert_same_row(
        self, widgets: tuple[QWidget, ...], *, label: str, tolerance: int = 3
    ) -> None:
        self.assertGreaterEqual(len(widgets), 2, label)
        centers = [self._center(widget) for widget in widgets]
        ys = [point.y() for point in centers]
        self.assertLessEqual(
            max(ys) - min(ys),
            tolerance,
            f"{label} 应位于同一行：{list(zip([w.objectName() for w in widgets], ys))}",
        )
        xs = [point.x() for point in centers]
        self.assertGreaterEqual(
            len(set(xs)), 2, f"{label} 不应被叠放/压成单列：{xs}"
        )
        for widget in widgets:
            self.assertGreater(widget.width(), 10, widget.objectName())
            self.assertGreater(widget.height(), 10, widget.objectName())

    def _assert_list_compact(self, instruments: OrderedInstrumentList) -> list[int]:
        rows = list(instruments._rows.values())
        self.assertGreater(len(rows), 0, instruments.objectName())
        self.assertEqual(
            instruments.sizePolicy().verticalPolicy(),
            QSizePolicy.Policy.Fixed,
            f"{instruments.objectName()} 不应纵向拉伸",
        )
        heights: list[int] = []
        for row in rows:
            container = row.container
            height = container.height()
            heights.append(height)
            self.assertGreater(height, 20, row.instrument.name)
            self.assertLessEqual(
                height, 40, f"{row.instrument.name} 行高异常：{height}"
            )
            self.assertEqual(
                container.minimumHeight(),
                container.maximumHeight(),
                f"{row.instrument.name} 行容器高度应固定",
            )
            self.assertEqual(
                container.sizePolicy().verticalPolicy(),
                QSizePolicy.Policy.Fixed,
                f"{row.instrument.name} 行容器不应纵向拉伸",
            )
            self.assertLessEqual(row.checkbox.height(), height)
            self.assertLessEqual(row.up_button.height(), height)
            self.assertLessEqual(row.down_button.height(), height)
            self.assertLessEqual(row.order_label.height(), height)

        self.assertLessEqual(
            max(heights) - min(heights),
            1,
            f"{instruments.objectName()} 各行高度不一致：{heights}",
        )
        expected_height = sum(heights)
        self.assertLessEqual(
            abs(instruments.height() - expected_height),
            4,
            f"{instruments.objectName()} 总高度应约等于行高之和："
            f"{instruments.height()} vs {expected_height}",
        )
        self.assertLessEqual(
            instruments.height(),
            len(rows) * 40 + 4,
            f"{instruments.objectName()} 存在额外纵向留白",
        )
        return heights

    def test_instrument_rows_are_compact_uniform_and_not_stretched(self) -> None:
        page = self.page
        all_primary_heights: list[int] = []
        # R1~R5 的主选列表都应使用紧凑的固定行高。
        for index, panel in enumerate(page.round_panels):
            page.round_tabs.setCurrentIndex(index)
            self._pump(4)
            all_primary_heights.extend(
                self._assert_list_compact(panel.primary_list)
            )
        self.assertLessEqual(max(all_primary_heights) - min(all_primary_heights), 1)

        page.round_tabs.setCurrentIndex(0)
        self._pump(4)
        panel = page.round_panels[0]
        primary = panel.primary_list
        before_heights = self._assert_list_compact(primary)
        before_list_height = primary.height()
        primary.set_checked_ids([primary.available_instruments()[0]])
        self._pump(3)
        self.assertEqual(
            [row.container.height() for row in primary._rows.values()],
            before_heights,
            "勾选/排序状态不得改变行高",
        )
        self.assertEqual(primary.height(), before_list_height)

        # 切到条件使用后，候补列表与条件规则提示同样不得被纵向拉伸。
        panel.mode_combo.setCurrentIndex(panel.mode_combo.findText("条件使用"))
        self._pump(6)
        self.assertFalse(panel.fallback_container.isHidden())
        self._assert_list_compact(panel.fallback_list)
        rule_label: QLabel | None = panel.findChild(
            QLabel, "r1_condition_rule_label"
        )
        self.assertIsNotNone(rule_label)
        if rule_label is not None:
            self.assertTrue(rule_label.isVisible())
            self.assertEqual(
                rule_label.text(), "按上一回合判定；R1 不成立，R2 起空条件成立"
            )
            self.assertLessEqual(
                rule_label.height(),
                max(32, rule_label.sizeHint().height() + 16),
                "条件规则提示不应被纵向拉伸",
            )

    def test_fields_share_rows_at_default_size_without_horizontal_overflow(self) -> None:
        page = self.page
        scroll = page.scroll_area
        root = page.form_root
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
        self.assertGreater(scroll.viewport().height(), 300)

        # 默认 1440×930：当前实测为 0 至数十像素的小幅竖向滚动；只做宽松上界。
        vertical_max = scroll.verticalScrollBar().maximum()
        self.assertGreaterEqual(vertical_max, 0)
        self.assertLessEqual(
            vertical_max, 100, f"默认尺寸竖向滚动范围异常偏大：{vertical_max}"
        )

        self._assert_same_row(
            (
                page.venue_combo,
                page.assistant_combo,
                page.instrument_group_combo,
            ),
            label="基础",
        )
        self._assert_same_row(
            (
                page.valuation_model_combo,
                page.valuation_config_combo,
                page.bidding_model_combo,
                page.valuation_help_button,
                page.bidding_help_button,
            ),
            label="模型",
        )
        self._assert_same_row(
            (
                page.valuation_description_label,
                page.bidding_description_label,
            ),
            label="模型介绍",
        )
        for label in (
            page.valuation_description_label,
            page.bidding_description_label,
        ):
            self.assertTrue(label.isVisible(), label.objectName())
            self.assertEqual(label.property("role"), "description")
            self.assertGreater(label.width(), 200, label.objectName())
        self._assert_same_row(
            (
                page.budget_ratio_help_button,
                page.budget_ratio_spin,
                page.budget_offset_help_button,
                page.budget_offset_spin,
            ),
            label="预算修正",
        )
        special = page.special_budget_spins
        self._assert_same_row(tuple(special[i] for i in (4, 7, 1)), label="特别预算第一行")
        self._assert_same_row(tuple(special[i] for i in (2, 3, 5)), label="特别预算第二行")
        self.assertNotEqual(
            self._center(special[4]).y(), self._center(special[2]).y()
        )
        self._assert_same_row(
            (
                page.exit_strategy_combo,
                page.report_check_checkbox,
                page.report_help_button,
            ),
            label="退出策略与举报",
        )
        self._assert_same_row(
            (page.max_games_spin, page.pending_clear_checkbox),
            label="启动",
        )

        # 仅阈值策略显示六个阈值；显示后六者必须在同一行。
        page.exit_strategy_combo.setCurrentIndex(
            page.exit_strategy_combo.findText("按回合系统估价阈值")
        )
        self._pump(6)
        self.assertFalse(page.exit_threshold_container.isHidden())
        self._assert_same_row(page.exit_threshold_spins, label="退出阈值")

        # 无大段底部空白：最后一个分组底部贴近根容器底部，且整体占据大部分视口。
        last_section = page.sections["launch"]
        last_bottom = last_section.mapTo(root, last_section.rect().bottomLeft()).y()
        slack = root.height() - last_bottom
        viewport_height = scroll.viewport().height()
        self.assertGreaterEqual(slack, 0)
        self.assertLessEqual(
            slack,
            max(140, int(viewport_height * 0.2)),
            f"页面底部出现大段空白：slack={slack}, viewport={viewport_height}",
        )
        self.assertGreaterEqual(
            last_bottom,
            int(viewport_height * 0.7),
            "表单内容高度过小，疑似布局留白",
        )
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)

    def test_minimum_window_has_no_horizontal_overflow_and_scrolls_to_bottom(self) -> None:
        page = self.page
        page.resize(1120, 700)
        self._pump(10)
        scroll = page.scroll_area
        viewport = scroll.viewport()
        self.assertTrue(page.isVisible())
        self.assertGreater(scroll.verticalScrollBar().maximum(), 0, "1120×700 应可竖向滚动")
        self.assertEqual(
            scroll.horizontalScrollBar().maximum(),
            0,
            "1120×700 不应出现水平溢出",
        )
        self.assertLessEqual(page.form_root.width(), viewport.width() + 1)

        # 模型说明与各帮助图标不得在 1120 宽度下溢出或被压出可视宽度。
        for name in (
            "valuation_description_label",
            "bidding_description_label",
        ):
            label: QLabel = getattr(page, name)
            self.assertTrue(label.isVisible(), name)
            self.assertGreater(label.width(), 200, name)
            right: int = label.mapTo(
                page.form_root, QPoint(label.width(), 0)
            ).x()
            self.assertLessEqual(right, page.form_root.width(), name)
        for name in (
            "valuation_help_button",
            "bidding_help_button",
            "budget_ratio_help_button",
            "budget_offset_help_button",
            "special_budget_help_button",
            "report_help_button",
        ):
            icon: QWidget = getattr(page, name)
            self.assertTrue(icon.isVisible(), name)
            self.assertEqual((icon.width(), icon.height()), (20, 20), name)
            right = icon.mapTo(page.form_root, QPoint(icon.width(), 0)).x()
            self.assertLessEqual(right, page.form_root.width(), name)

        scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
        self._pump(6)
        launch = page.sections["launch"]
        top_left = launch.mapTo(viewport, QPoint(0, 0))
        bottom_right = launch.mapTo(viewport, QPoint(launch.width(), launch.height()))
        self.assertGreaterEqual(top_left.y(), -2)
        self.assertLessEqual(
            bottom_right.y(),
            viewport.height() + 2,
            "滚到底后启动区应完整可见",
        )
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)

        # 窄窗口下基础/模型字段仍应保持单行且不裁切（按实际布局的宽松容差）。
        self._assert_same_row(
            (
                page.venue_combo,
                page.assistant_combo,
                page.instrument_group_combo,
            ),
            label="1120 宽基础",
            tolerance=4,
        )
        self._assert_same_row(
            (
                page.valuation_model_combo,
                page.valuation_config_combo,
                page.bidding_model_combo,
                page.valuation_help_button,
                page.bidding_help_button,
            ),
            label="1120 宽模型",
            tolerance=4,
        )
        self._assert_same_row(
            (
                page.valuation_description_label,
                page.bidding_description_label,
            ),
            label="1120 宽模型介绍",
            tolerance=4,
        )


if __name__ == "__main__":
    unittest.main()
