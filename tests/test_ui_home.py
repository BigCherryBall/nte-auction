"""P6 主界面（欢迎/环境/导航）离屏 UI 测试。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QLabel,
    QLineEdit,
    QSpinBox,
)

from nte_auction.app.model_catalog import ModelCatalog
from nte_auction.app.paths import ApplicationPaths
from nte_auction.app.version import APP_VERSION
from nte_auction.ui.home_page import HomePage


def _ensure_app() -> QApplication:
    existing: QApplication | None = QApplication.instance()
    if existing is not None:
        return existing
    return QApplication([])


def _visible_texts(page: HomePage) -> str:
    labels: list[QLabel] = page.findChildren(QLabel)
    return "\n".join(label.text() for label in labels)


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

    def test_home_shows_welcome_version_models_history_and_runtime_boundary(self) -> None:
        page: HomePage = self._make()
        self.assertEqual(page.objectName(), "home_page")
        text: str = _visible_texts(page)
        self.assertIn("欢迎回来", text)
        self.assertIn(f"v{APP_VERSION}", text)
        self.assertIn("单格均价基线模型", text)
        self.assertIn("simple_linear", text)
        self.assertIn("227 件", text)
        self.assertIn(str(self.paths.database_path), text)
        self.assertIn("待 P7 联调接线", text)
        self.assertIn("不会向游戏发送任何输入", text)
        self.assertIn("不包含联网检查或自动下载更新", text)
        self.assertIn("角色请先在游戏内选好", text)
        self.assertIn("第 6 回合不能使用道具", text)
        self.assertIn("停止在下一个安全检查点生效", text)
        self.assertIsNotNone(page.findChild(QFrame, "home_status_runtime"))
        self.assertIsNotNone(page.findChild(QFrame, "home_status_models"))
        self.assertIsNotNone(page.findChild(QFrame, "home_status_history"))
        self.assertIsNotNone(page.findChild(QFrame, "home_status_environment"))

    def test_home_has_no_configuration_inputs(self) -> None:
        page: HomePage = self._make()
        self.assertEqual(page.findChildren(QComboBox), [])
        self.assertEqual(page.findChildren(QSpinBox), [])
        self.assertEqual(page.findChildren(QDoubleSpinBox), [])
        self.assertEqual(page.findChildren(QLineEdit), [])

    def test_navigation_buttons_emit_requested_signals(self) -> None:
        page: HomePage = self._make()
        auto_count: list[int] = []
        history_count: list[int] = []
        page.open_auto_requested.connect(lambda: auto_count.append(1))
        page.open_history_requested.connect(lambda: history_count.append(1))
        self.assertEqual(page.open_auto_button.text(), "配置自动拍卖")
        self.assertEqual(page.open_history_button.text(), "查看对局数据")
        page.open_auto_button.click()
        page.open_history_button.click()
        self.assertEqual(auto_count, [1])
        self.assertEqual(history_count, [1])

    def test_runtime_ready_variant_changes_engine_status(self) -> None:
        page: HomePage = self._make(runtime_ready=True)
        text: str = _visible_texts(page)
        self.assertIn("已接线", text)
        self.assertIn("真实眼睛/手与自动拍卖会话已由入口装配", text)
        self.assertNotIn("待 P7 联调接线", text)
        self.assertNotIn("不会向游戏发送任何输入", text)

    def test_home_survives_small_window_without_config_inputs(self) -> None:
        page: HomePage = self._make()
        page.resize(900, 560)
        page.show()
        self.app.processEvents()
        self.assertTrue(page.isVisible())
        page.close()
        self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
