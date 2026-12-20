"""主界面（概览）离屏 UI 测试。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QDateEdit,
    QDoubleSpinBox,
    QFrame,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QWidget,
)

from nte_auction.app.model_catalog import ModelCatalog
from nte_auction.app.paths import ApplicationPaths
from nte_auction.ui.home_page import HomePage


def _ensure_app() -> QApplication:
    existing: QApplication | None = QApplication.instance()
    if existing is not None:
        return existing
    return QApplication([])


def _visible_labels(page: HomePage) -> list[QLabel]:
    return [label for label in page.findChildren(QLabel) if not label.isHidden()]


def _visible_texts(page: HomePage) -> str:
    return "\n".join(label.text() for label in _visible_labels(page))


class HomePageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app: QApplication = _ensure_app()
        cls.catalog: ModelCatalog = ModelCatalog.load_default()
        cls.tmp: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        cls.paths: ApplicationPaths = ApplicationPaths.for_runtime_dir(
            Path(cls.tmp.name)
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def _make(self, *, runtime_ready: bool = False) -> HomePage:
        page: HomePage = HomePage(
            paths=self.paths,
            catalog=self.catalog,
            runtime_ready=runtime_ready,
        )
        self.addCleanup(page.deleteLater)
        return page

    def test_home_shows_welcome_and_compact_summary_without_old_long_copy(self) -> None:
        page: HomePage = self._make()
        self.assertEqual(page.objectName(), "home_page")
        title: QLabel | None = page.findChild(QLabel, "homeSectionTitle")
        self.assertIsNotNone(title)
        if title is not None:
            self.assertEqual(title.text(), "欢迎使用妮夏宝贝")
            self.assertEqual(title.property("role"), "sectionTitle")

        panel: QFrame | None = page.findChild(QFrame, "home_status_panel")
        self.assertIsNotNone(panel)
        pill: QLabel | None = page.findChild(QLabel, "homePill")
        self.assertIsNotNone(pill)
        if pill is None:
            self.fail("缺少概览就绪 pill")
        self.assertEqual(pill.text(), "未就绪")
        self.assertEqual(pill.property("state"), "warn")

        valuation_names: str = "、".join(
            info.display_name for info in self.catalog.valuation_models
        )
        bidding_names: str = "、".join(
            info.display_name for info in self.catalog.bidding_models
        )
        expected_labels: list[str] = [
            "欢迎使用妮夏宝贝",
            "未就绪",
            "估价模型",
            valuation_names,
            "出价模型",
            bidding_names,
            "图鉴",
            f"{len(self.catalog.catalog.items)} 件",
        ]
        self.assertCountEqual(
            [label.text() for label in _visible_labels(page)], expected_labels
        )
        models_value: QLabel | None = page.findChild(QLabel, "home_status_models")
        self.assertIsNotNone(models_value)
        if models_value is not None:
            self.assertEqual(models_value.text(), valuation_names)
        self.assertEqual(page.catalog_value.text(), "227 件")
        # 出价模型显示名已去掉内部 id；页面不展示模型说明/后台参数。
        self.assertIn(bidding_names, _visible_texts(page))
        self.assertNotIn("simple_linear", _visible_texts(page))

        # 旧欢迎/说明/清单卡片与状态项均已移除。
        for old_name in (
            "homeContent",
            "homeHero",
            "homeKicker",
            "homeTitle",
            "homeLead",
            "homeUpdateCard",
            "homeChecklistCard",
            "home_status_history",
            "home_status_runtime",
            "home_status_environment",
        ):
            with self.subTest(old_object=old_name):
                self.assertIsNone(page.findChild(QWidget, old_name))
        for old_copy in (
            "欢迎回来",
            "更新信息",
            "开始前请核对",
            "不会向游戏发送任何输入",
            "不包含联网检查或自动下载更新",
            "角色请先在游戏内选好",
            "第 6 回合不能使用道具",
            "停止在下一个安全检查点生效",
            "已接线",
            "未装配实机会话",
        ):
            with self.subTest(old_copy=old_copy):
                self.assertNotIn(old_copy, _visible_texts(page))

        # Home 自身无 tooltip；版本号只显示在 MainWindow 顶栏。
        self.assertEqual(
            [w.toolTip() for w in page.findChildren(QWidget) if w.toolTip()], []
        )

    def test_home_has_no_configuration_inputs(self) -> None:
        page: HomePage = self._make()
        self.assertEqual(page.findChildren(QComboBox), [])
        self.assertEqual(page.findChildren(QSpinBox), [])
        self.assertEqual(page.findChildren(QDoubleSpinBox), [])
        self.assertEqual(page.findChildren(QAbstractSpinBox), [])
        self.assertEqual(page.findChildren(QLineEdit), [])
        self.assertEqual(page.findChildren(QDateEdit), [])

    def test_navigation_buttons_emit_requested_signals(self) -> None:
        page: HomePage = self._make()
        auto_count: list[int] = []
        history_count: list[int] = []
        page.open_auto_requested.connect(lambda: auto_count.append(1))
        page.open_history_requested.connect(lambda: history_count.append(1))
        self.assertEqual(page.open_auto_button.text(), "配置自动拍卖")
        self.assertEqual(page.open_history_button.text(), "查看对局数据")
        self.assertEqual(
            len(page.findChildren(QPushButton)),
            2,
            "Home 只应有两个入口按钮，不承载其他表单操作",
        )
        page.open_auto_button.click()
        page.open_history_button.click()
        self.assertEqual(auto_count, [1])
        self.assertEqual(history_count, [1])

    def test_runtime_ready_only_changes_ready_pill_and_state(self) -> None:
        idle_page: HomePage = self._make(runtime_ready=False)
        ready_page: HomePage = self._make(runtime_ready=True)

        idle_pill: QLabel | None = idle_page.findChild(QLabel, "homePill")
        ready_pill: QLabel | None = ready_page.findChild(QLabel, "homePill")
        if idle_pill is None or ready_pill is None:
            self.fail("缺少概览就绪 pill")
        self.assertEqual(idle_pill.text(), "未就绪")
        self.assertEqual(idle_pill.property("state"), "warn")
        self.assertEqual(ready_pill.text(), "就绪")
        self.assertEqual(ready_pill.property("state"), "ok")
        self.assertNotEqual(idle_pill.text(), ready_pill.text())

        idle_texts: list[str] = [label.text() for label in _visible_labels(idle_page)]
        ready_texts: list[str] = [label.text() for label in _visible_labels(ready_page)]
        self.assertEqual(
            [text for text in idle_texts if text != "未就绪"],
            [text for text in ready_texts if text != "就绪"],
        )
        # 不再存在旧版“已接线/真实眼睛/实机会话”等说明性文案。
        for old_prose in (
            "已接线",
            "未装配实机会话",
            "真实眼睛/手与自动拍卖会话已由入口装配",
            "不会向游戏发送任何输入",
            "开始前会检查管理员权限/游戏窗口/OCR",
        ):
            with self.subTest(old_prose=old_prose):
                self.assertNotIn(old_prose, _visible_texts(ready_page))

    def test_summary_is_one_line_and_home_survives_small_window(self) -> None:
        page: HomePage = self._make()
        page.resize(900, 560)
        page.show()
        self.app.processEvents()
        self.assertTrue(page.isVisible())
        self.assertGreater(page.width(), 0)

        panel: QFrame | None = page.findChild(QFrame, "home_status_panel")
        if panel is None:
            self.fail("缺少单行状态卡")
        labels: list[QLabel] = panel.findChildren(QLabel)
        self.assertGreaterEqual(len(labels), 7)
        centers: list[int] = [
            label.mapTo(page, QPoint(0, label.height() // 2)).y()
            for label in labels
        ]
        self.assertLessEqual(
            max(centers) - min(centers), 3, "概览摘要应保持单行排布"
        )
        self.assertLessEqual(panel.height(), 64, "单行摘要不应被纵向拉伸")
        self.assertGreaterEqual(panel.width(), 400)
        self.assertEqual(page.findChildren(QComboBox), [])
        page.close()
        self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
