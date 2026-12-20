"""主界面：一屏状态概览与两个入口按钮，不承载配置或解释文字。"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from nte_auction.app.model_catalog import ModelCatalog
from nte_auction.app.paths import ApplicationPaths
from nte_auction.app.version import APP_VERSION


class HomePage(QWidget):
    """只展示就绪状态与入口；无配置输入。"""

    open_auto_requested: Signal = Signal()
    open_history_requested: Signal = Signal()

    _app_version: str
    _paths: ApplicationPaths
    _catalog: ModelCatalog
    _runtime_ready: bool

    open_auto_button: QPushButton
    open_history_button: QPushButton

    def __init__(
        self,
        *,
        paths: ApplicationPaths,
        catalog: ModelCatalog,
        runtime_ready: bool = False,
        app_version: str = APP_VERSION,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        if not isinstance(paths, ApplicationPaths):
            raise TypeError("paths 必须是 ApplicationPaths")
        if not isinstance(catalog, ModelCatalog):
            raise TypeError("catalog 必须是 ModelCatalog")
        self._app_version = app_version
        self._paths = paths
        self._catalog = catalog
        self._runtime_ready = runtime_ready

        self.setObjectName("home_page")
        layout: QVBoxLayout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(10)

        top: QHBoxLayout = QHBoxLayout()
        top.setSpacing(8)
        title: QLabel = QLabel("欢迎使用妮夏宝贝")
        title.setObjectName("homeSectionTitle")
        title.setProperty("role", "sectionTitle")
        top.addWidget(title)
        top.addStretch(1)
        self.open_auto_button = QPushButton("配置自动拍卖")
        self.open_auto_button.setObjectName("home_open_auto_button")
        self.open_history_button = QPushButton("查看对局数据")
        self.open_history_button.setObjectName("home_open_history_button")
        self.open_auto_button.clicked.connect(self._emit_open_auto)
        self.open_history_button.clicked.connect(self._emit_open_history)
        top.addWidget(self.open_auto_button)
        top.addWidget(self.open_history_button)
        layout.addLayout(top)

        strip: QFrame = QFrame()
        strip.setObjectName("home_status_panel")
        strip.setProperty("card", True)
        strip.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )
        strip_layout: QHBoxLayout = QHBoxLayout(strip)
        strip_layout.setContentsMargins(14, 10, 14, 10)
        strip_layout.setSpacing(8)

        self.ready_pill = QLabel("就绪" if runtime_ready else "未就绪")
        self.ready_pill.setObjectName("homePill")
        self.ready_pill.setProperty("state", "ok" if runtime_ready else "warn")
        self.ready_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        strip_layout.addWidget(self.ready_pill)
        strip_layout.addSpacing(4)

        valuation_names: str = "、".join(
            info.display_name for info in self._catalog.valuation_models
        )
        bidding_names: str = "、".join(
            info.display_name for info in self._catalog.bidding_models
        )
        catalog_count: int = len(self._catalog.catalog.items)
        self.models_value = self._status_item(
            strip_layout, "估价模型", valuation_names
        )
        self.models_value.setObjectName("home_status_models")
        self._status_item(strip_layout, "出价模型", bidding_names)
        self.catalog_value = self._status_item(
            strip_layout, "图鉴", f"{catalog_count} 件"
        )
        strip_layout.addStretch(1)
        layout.addWidget(strip)
        layout.addStretch(1)

    @staticmethod
    def _status_item(layout: QHBoxLayout, caption: str, value: str) -> QLabel:
        caption_label: QLabel = QLabel(caption)
        caption_label.setProperty("role", "hint")
        value_label: QLabel = QLabel(value)
        value_label.setProperty("role", "statusValue")
        layout.addWidget(caption_label)
        layout.addWidget(value_label)
        layout.addSpacing(8)
        return value_label

    # ------------------------------------------------------------------ 动作
    def _emit_open_auto(self) -> None:
        self.open_auto_requested.emit()

    def _emit_open_history(self) -> None:
        self.open_history_requested.emit()
