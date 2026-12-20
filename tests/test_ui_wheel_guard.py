"""全局滚轮约束测试：滚轮只滚动页面，不改变可调值控件的值。

全部输入均为 ``QApplication.sendEvent`` 合成的 ``QWheelEvent`` 或 ``QTest``
键盘事件，不触碰真实系统鼠标/键盘；页面只使用离屏 Qt。
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QDate, QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QDateEdit,
    QLineEdit,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
)

from nte_auction.app.model_catalog import ModelCatalog
from nte_auction.app.bootstrap import build_services
from nte_auction.app.paths import ApplicationPaths
from nte_auction.ui.auto_auction_page import AutoAuctionPage
from nte_auction.ui.history_page import HistoryPage


def _ensure_app() -> QApplication:
    existing: QApplication | None = QApplication.instance()
    if existing is not None:
        return existing
    return QApplication([])


class WheelGuardTests(unittest.TestCase):
    """Auto 页的各类可调值控件不响应滚轮；页面、表格和文本浏览器仍可滚动。"""

    app: QApplication
    catalog: ModelCatalog

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_app()
        cls.catalog = ModelCatalog.load_default()

    def setUp(self) -> None:
        self.page = AutoAuctionPage(self.catalog)
        self.page.resize(1120, 700)
        self.page.show()
        self._pump(6)

    def tearDown(self) -> None:
        try:
            self.page.close()
            self.page.deleteLater()
            self._pump(4)
        finally:
            super().tearDown()

    # ------------------------------------------------------------------ 合成事件
    def _pump(self, times: int = 3) -> None:
        for _ in range(times):
            QApplication.processEvents()

    def _send_wheel(self, target: object, *, delta_y: int = -120) -> bool:
        """向目标控件发送一次合成滚轮事件（angleDelta y=-120）。"""
        if not hasattr(target, "rect"):
            self.fail(f"滚轮目标不是 QWidget：{target!r}")
        center = target.rect().center()
        event = QWheelEvent(
            QPointF(center),
            QPointF(target.mapToGlobal(center)),
            QPoint(0, 0),
            QPoint(0, delta_y),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        dispatched: bool = QApplication.sendEvent(target, event)
        self._pump(4)
        return dispatched

    def _scroll_value(self) -> int:
        return self.page.scroll_area.verticalScrollBar().value()

    def _reset_scroll(self) -> None:
        self.page.scroll_area.verticalScrollBar().setValue(0)
        self._pump(2)
        self.assertEqual(self._scroll_value(), 0)

    # ------------------------------------------------------------------ 测试
    def test_spin_boxes_and_internal_line_edits_ignore_wheel(self) -> None:
        threshold_index = self.page.exit_strategy_combo.findText(
            "按回合系统估价阈值"
        )
        self.assertGreaterEqual(threshold_index, 0)
        self.page.exit_strategy_combo.setCurrentIndex(threshold_index)
        self._pump(4)
        spins: tuple[QAbstractSpinBox, ...] = (
            self.page.max_games_spin,
            self.page.budget_offset_spin,
            self.page.budget_ratio_spin,
            self.page.exit_threshold_spins[0],
            self.page.special_budget_spins[4],
        )
        for spin in spins:
            self.assertTrue(spin.isVisible(), spin.objectName())
            line_edit: QLineEdit | None = spin.lineEdit()
            self.assertIsNotNone(line_edit, f"{spin.objectName()} 缺少内部编辑器")
            for target_name, target in (
                ("spin", spin),
                ("internal_line_edit", line_edit),
            ):
                with self.subTest(spin=spin.objectName(), target=target_name):
                    assert target is not None
                    before = spin.value()
                    changes: list[object] = []
                    spin.valueChanged.connect(changes.append)
                    self._reset_scroll()
                    self._send_wheel(target)
                    self.assertEqual(spin.value(), before, "滚轮不得改变数值")
                    self.assertEqual(changes, [], "滚轮不得发出 valueChanged")
                    self.assertGreater(
                        self._scroll_value(),
                        0,
                        "滚轮应转交外层 QScrollArea 并滚动页面",
                    )

    def test_combo_boxes_ignore_wheel_and_scroll_page(self) -> None:
        combos: tuple[QComboBox, ...] = (
            self.page.venue_combo,
            self.page.valuation_config_combo,
            self.page.exit_strategy_combo,
        )
        for combo in combos:
            with self.subTest(combo=combo.objectName()):
                self.assertTrue(combo.isVisible(), combo.objectName())
                before_index = combo.currentIndex()
                before_text = combo.currentText()
                changes: list[int] = []
                combo.currentIndexChanged.connect(changes.append)
                self._reset_scroll()
                self._send_wheel(combo)
                self.assertEqual(combo.currentIndex(), before_index)
                self.assertEqual(combo.currentText(), before_text)
                self.assertEqual(changes, [], "滚轮不得发出 currentIndexChanged")
                self.assertGreater(self._scroll_value(), 0)

    def test_tab_bar_keeps_current_round_and_scrolls_page(self) -> None:
        tabs = self.page.round_tabs
        tab_bar = tabs.tabBar()
        self.assertEqual(tabs.currentIndex(), 0)
        changes: list[int] = []
        tabs.currentChanged.connect(changes.append)
        self._reset_scroll()
        self._send_wheel(tab_bar)
        self.assertEqual(tabs.currentIndex(), 0, "滚轮不得切换回合标签")
        self.assertEqual(changes, [], "滚轮不得发出 currentChanged")
        self.assertGreater(self._scroll_value(), 0)

    def test_budget_spin_wheel_scrolls_at_minimum_window(self) -> None:
        """1120×700 下页面必须可滚；滚轮落在预算 spin 上不调值但滚页面。"""
        scroll = self.page.scroll_area
        self.assertGreater(scroll.verticalScrollBar().maximum(), 0)
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)

        spin: QSpinBox = self.page.budget_offset_spin
        spin.setValue(250_000)
        before = spin.value()
        changes: list[int] = []
        spin.valueChanged.connect(changes.append)
        self._reset_scroll()
        self._send_wheel(spin)
        self.assertEqual(spin.value(), before)
        self.assertEqual(changes, [])
        self.assertGreater(self._scroll_value(), 0)

    def test_programmatic_and_keyboard_editing_still_work_after_wheel(self) -> None:
        spin = self.page.budget_ratio_spin
        self._reset_scroll()
        self._send_wheel(spin)
        self.assertEqual(spin.value(), 0.0)

        spin_signals: list[float] = []
        spin.valueChanged.connect(spin_signals.append)
        spin.setValue(1.25)
        self.assertEqual(spin.value(), 1.25)
        self.assertEqual(spin_signals, [1.25])

        spin.setFocus()
        self._pump(2)
        QTest.keyClick(spin, Qt.Key.Key_Up)
        self._pump(3)
        self.assertGreater(spin.value(), 1.25, "滚轮约束后键盘 ↑ 仍应能调值")

        combo = self.page.venue_combo
        self._reset_scroll()
        before_index = combo.currentIndex()
        self._send_wheel(combo)
        self.assertEqual(combo.currentIndex(), before_index)

        combo.setCurrentIndex(2)
        self.assertEqual(combo.currentIndex(), 2)
        combo_signals: list[int] = []
        combo.currentIndexChanged.connect(combo_signals.append)
        combo.setCurrentIndex(0)
        self.assertEqual(combo_signals, [0])
        self.assertEqual(combo.currentIndex(), 0)

        QTest.keyClick(combo, Qt.Key.Key_Down)
        self._pump(3)
        self.assertEqual(combo.currentIndex(), 1, "滚轮约束后键盘 ↓ 仍应能切换选项")
        self.assertEqual(combo.currentText(), "珊瑚场")

        # 程序性切换回合标签不被全局过滤器干扰。
        self.page.round_tabs.setCurrentIndex(2)
        self.assertEqual(self.page.round_tabs.currentIndex(), 2)

    def test_wheel_still_scrolls_table_and_text_browser(self) -> None:
        """滚轮过滤器只处理可调值宿主，不能误伤表格/富文本自身滚动。"""
        table = QTableWidget(60, 2)
        for row in range(60):
            table.setItem(row, 0, QTableWidgetItem(f"row-{row:02d}"))
            table.setItem(row, 1, QTableWidgetItem(str(row)))
        table.resize(420, 220)
        table.show()
        self.addCleanup(table.deleteLater)
        self.app.processEvents()
        self.assertGreater(table.verticalScrollBar().maximum(), 0)
        table.verticalScrollBar().setValue(0)
        self._send_wheel(table.viewport())
        self.assertGreater(table.verticalScrollBar().value(), 0)

        browser = QTextBrowser()
        browser.setHtml("".join(f"<p>记录行 {index}</p>" for index in range(120)))
        browser.resize(420, 220)
        browser.show()
        self.addCleanup(browser.deleteLater)
        self.app.processEvents()
        self.assertGreater(browser.verticalScrollBar().maximum(), 0)
        browser.verticalScrollBar().setValue(0)
        self._send_wheel(browser.viewport())
        self.assertGreater(browser.verticalScrollBar().value(), 0)


class HistoryWheelGuardTests(unittest.TestCase):
    """HistoryPage 独立构造时也安装约束：日期/下拉不调值，详情照常滚动。"""

    app: QApplication

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _ensure_app()

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.services = build_services(
            ApplicationPaths.for_runtime_dir(Path(self._tmp.name))
        )
        self.addCleanup(self.services.close)
        self.page = HistoryPage(
            self.services.history, self.services.history_options
        )
        self.page.resize(1120, 700)
        self.page.show()
        for _ in range(6):
            QApplication.processEvents()
        self.addCleanup(self._dispose_page)

    def _dispose_page(self) -> None:
        self.page.close()
        self.page.deleteLater()
        for _ in range(3):
            QApplication.processEvents()

    def _send_wheel(self, target: object, *, delta_y: int = -120) -> None:
        center = target.rect().center()
        event = QWheelEvent(
            QPointF(center),
            QPointF(target.mapToGlobal(center)),
            QPoint(0, 0),
            QPoint(0, delta_y),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(target, event)
        for _ in range(4):
            QApplication.processEvents()

    def test_date_edit_and_combos_ignore_wheel(self) -> None:
        date_edit: QDateEdit | None = self.page.findChild(
            QDateEdit, "finished_from_date"
        )
        self.assertIsNotNone(date_edit)
        assert date_edit is not None
        date_edit.setDate(QDate(2026, 12, 20))
        for _ in range(3):
            QApplication.processEvents()
        before_date = date_edit.date()
        date_changes: list[QDate] = []
        date_edit.dateChanged.connect(date_changes.append)
        self._send_wheel(date_edit)
        self.assertEqual(date_edit.date(), before_date)
        self.assertEqual(date_changes, [])

        combo: QComboBox | None = self.page.findChild(QComboBox, "venue_combo")
        self.assertIsNotNone(combo)
        assert combo is not None
        before_index = combo.currentIndex()
        before_text = combo.currentText()
        combo_changes: list[int] = []
        combo.currentIndexChanged.connect(combo_changes.append)
        self._send_wheel(combo)
        self.assertEqual(combo.currentIndex(), before_index)
        self.assertEqual(combo.currentText(), before_text)
        self.assertEqual(combo_changes, [])

    def test_detail_browser_still_scrolls_with_wheel(self) -> None:
        browser: QTextBrowser | None = self.page.findChild(
            QTextBrowser, "detail_browser"
        )
        self.assertIsNotNone(browser)
        assert browser is not None
        browser.setHtml("".join(f"<p>记录行 {index}</p>" for index in range(120)))
        for _ in range(4):
            QApplication.processEvents()
        self.assertGreater(browser.verticalScrollBar().maximum(), 0)
        browser.verticalScrollBar().setValue(0)
        self._send_wheel(browser.viewport())
        self.assertGreater(browser.verticalScrollBar().value(), 0)


if __name__ == "__main__":
    unittest.main()
