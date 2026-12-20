"""主界面：欢迎、版本/更新信息、环境状态与前往其余标签的入口。"""

from __future__ import annotations

import html
import platform

from PySide6 import __version__ as PYSIDE_VERSION
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from nte_auction.app.model_catalog import ModelCatalog
from nte_auction.app.paths import ApplicationPaths
from nte_auction.app.version import APP_VERSION


class HomePage(QWidget):
    """只展示欢迎与环境摘要；不承载任何必要配置。"""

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
        outer: QVBoxLayout = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        scroll: QScrollArea = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)

        content: QWidget = QWidget()
        content.setObjectName("homeContent")
        layout: QVBoxLayout = QVBoxLayout(content)
        layout.setContentsMargins(26, 24, 26, 24)
        layout.setSpacing(18)
        layout.addWidget(self._build_hero())
        layout.addWidget(self._section_title("环境状态", "仅展示当前离线装配；不在此页修改配置。"))
        layout.addLayout(self._build_status_cards())
        lower: QHBoxLayout = QHBoxLayout()
        lower.setSpacing(14)
        lower.addWidget(
            self._notice_card(
                "homeUpdateCard",
                "更新信息",
                "\n".join(
                    (
                        f"当前版本 v{self._app_version}，阶段：P6 桌面 UI。",
                        "本项目不包含联网检查或自动下载更新；更新请使用新的发布包。",
                        "真实自动拍卖接线、实机联调与打包在 P7 完成，后续另行说明。",
                    )
                ),
            ),
            1,
        )
        lower.addWidget(
            self._notice_card(
                "homeChecklistCard",
                "开始前请核对",
                "\n".join(
                    (
                        "· 角色请先在游戏内选好；程序只核对，不自动切换。",
                        "· 场地、仪器组由程序核对并切换；补充仪器由程序点击。",
                        "· 未决动作会触发启动阻断；只有已核对游戏处于安全页面，才勾选一次性清除确认。",
                        "· 第 6 回合不能使用道具，界面只提供 R1~R5 道具配置。",
                        "· 停止在下一个安全检查点生效；已发出的不可撤销动作会先等待确认。",
                    )
                ),
            ),
            1,
        )
        layout.addLayout(lower)
        layout.addStretch(1)
        scroll.setWidget(content)

    # ------------------------------------------------------------------ 构建
    def _build_hero(self) -> QFrame:
        hero: QFrame = QFrame()
        hero.setObjectName("homeHero")
        layout: QHBoxLayout = QHBoxLayout(hero)
        layout.setContentsMargins(28, 24, 26, 24)
        layout.setSpacing(24)

        left: QVBoxLayout = QVBoxLayout()
        left.setSpacing(9)
        kicker: QLabel = QLabel("异环 · 即刻落槌  /  离线桌面辅助")
        kicker.setObjectName("homeKicker")
        title: QLabel = QLabel("欢迎回来，准备开始今天的拍卖。")
        title.setObjectName("homeTitle")
        title.setWordWrap(True)
        lead: QLabel = QLabel(
            "在一个窗口里完成运行配置、查看只读运行状态，并在局末回到对局数据复盘。"
            " P6 已交付完整桌面界面、模型与溯源装配、运行宿主和历史数据页；"
            "真实游戏联调在 P7 接入。"
        )
        lead.setObjectName("homeLead")
        lead.setWordWrap(True)
        lead.setMaximumWidth(760)
        actions: QHBoxLayout = QHBoxLayout()
        actions.setSpacing(10)
        self.open_auto_button = QPushButton("配置自动拍卖")
        self.open_auto_button.setObjectName("home_open_auto_button")
        self.open_auto_button.setMinimumHeight(38)
        self.open_history_button = QPushButton("查看对局数据")
        self.open_history_button.setObjectName("home_open_history_button")
        self.open_history_button.setMinimumHeight(38)
        self.open_auto_button.clicked.connect(self._emit_open_auto)
        self.open_history_button.clicked.connect(self._emit_open_history)
        actions.addWidget(self.open_auto_button)
        actions.addWidget(self.open_history_button)
        actions.addStretch(1)
        left.addWidget(kicker)
        left.addWidget(title)
        left.addWidget(lead)
        left.addSpacing(3)
        left.addLayout(actions)
        layout.addLayout(left, 1)

        stats: QFrame = QFrame()
        stats.setObjectName("homeHeroStats")
        stats_layout: QVBoxLayout = QVBoxLayout(stats)
        stats_layout.setContentsMargins(20, 16, 20, 16)
        stats_layout.setSpacing(10)
        for value, label in (
            ("2", "个已登记模型"),
            ("3", "个一级页面"),
            ("10000", "局历史默认保留"),
        ):
            stats_layout.addLayout(self._hero_stat(value, label))
        stats_layout.addStretch(1)
        stats.setMinimumWidth(190)
        stats.setMaximumWidth(230)
        layout.addWidget(stats)
        return hero

    def _hero_stat(self, value: str, label: str) -> QHBoxLayout:
        row: QHBoxLayout = QHBoxLayout()
        row.setSpacing(8)
        value_label: QLabel = QLabel(value)
        value_label.setObjectName("homeStatValue")
        value_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        value_label.setMinimumWidth(58)
        text: QLabel = QLabel(label)
        text.setObjectName("homeStatLabel")
        row.addWidget(value_label)
        row.addWidget(text)
        row.addStretch(1)
        return row

    def _section_title(self, title: str, subtitle: str) -> QWidget:
        wrapper: QWidget = QWidget()
        layout: QVBoxLayout = QVBoxLayout(wrapper)
        layout.setContentsMargins(2, 2, 2, 0)
        layout.setSpacing(2)
        title_label: QLabel = QLabel(title)
        title_label.setObjectName("homeSectionTitle")
        subtitle_label: QLabel = QLabel(subtitle)
        subtitle_label.setObjectName("homeSectionSubtitle")
        subtitle_label.setWordWrap(True)
        layout.addWidget(title_label)
        layout.addWidget(subtitle_label)
        return wrapper

    def _build_status_cards(self) -> QGridLayout:
        grid: QGridLayout = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(14)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        valuation_names: str = "、".join(
            info.display_name for info in self._catalog.valuation_models
        )
        bidding_names: str = "、".join(
            info.display_name for info in self._catalog.bidding_models
        )
        config_count: int = sum(
            len(info.configs) for info in self._catalog.valuation_models
        )
        catalog_count: int = len(self._catalog.catalog.items)
        models_card: QFrame = self._status_card(
            "home_status_models",
            "模型与图鉴资源",
            "ok",
            "已就绪",
            (
                f"估价：{valuation_names}（{config_count} 个配置档）",
                f"出价：{bidding_names}",
                f"图鉴 {catalog_count} 件；权重摘要已随模型快照进入运行溯源。",
            ),
        )
        history_card: QFrame = self._status_card(
            "home_status_history",
            "对局历史库",
            "ok",
            "已打开",
            (
                f"数据库：{self._paths.database_path}",
                "整局一次事务写入；默认保留最新 10000 局；只读筛选、分页、详情与真值统计。",
            ),
        )
        if self._runtime_ready:
            runtime_state: str = "ok"
            runtime_tag: str = "已接线"
            runtime_lines: tuple[str, ...] = (
                "真实眼睛/手与自动拍卖会话已由入口装配。",
                "运行前仍会执行启动安全门与预检；停止只在安全检查点生效。",
            )
        else:
            runtime_state = "warn"
            runtime_tag = "待 P7 联调接线"
            runtime_lines = (
                "P6 已就绪：配置校验、模型/溯源装配、工作线程宿主与停止信号。",
                "真实眼睛/手与游戏操作尚未接线；当前“开始拍卖”只会校验配置并提示未接线，"
                "不会向游戏发送任何输入。",
            )
        runtime_card: QFrame = self._status_card(
            "home_status_runtime",
            "自动拍卖引擎",
            runtime_state,
            runtime_tag,
            runtime_lines,
        )
        env_card: QFrame = self._status_card(
            "home_status_environment",
            "运行环境",
            "neutral",
            "离线",
            (
                f"应用 v{self._app_version} · Python {platform.python_version()} · PySide6 {PYSIDE_VERSION}",
                "所有资源随安装包提供；不联网检查更新、不云同步、不上传对局数据。",
            ),
        )
        grid.addWidget(models_card, 0, 0)
        grid.addWidget(history_card, 0, 1)
        grid.addWidget(runtime_card, 1, 0)
        grid.addWidget(env_card, 1, 1)
        return grid

    def _status_card(
        self,
        object_name: str,
        title: str,
        state: str,
        tag: str,
        lines: tuple[str, ...],
    ) -> QFrame:
        card: QFrame = QFrame()
        card.setObjectName(object_name)
        card.setProperty("card", True)
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout: QVBoxLayout = QVBoxLayout(card)
        layout.setContentsMargins(17, 14, 17, 14)
        layout.setSpacing(6)
        head: QHBoxLayout = QHBoxLayout()
        head.setSpacing(8)
        title_label: QLabel = QLabel(title)
        title_label.setObjectName("homeCardTitle")
        pill: QLabel = QLabel(tag)
        pill.setObjectName("homePill")
        pill.setProperty("state", state)
        pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        head.addWidget(title_label)
        head.addStretch(1)
        head.addWidget(pill)
        layout.addLayout(head)
        for index, line in enumerate(lines):
            detail: QLabel = QLabel(html.escape(line))
            detail.setObjectName("homeCardBody" if index == 0 else "homeCardMuted")
            detail.setWordWrap(True)
            detail.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
            )
            layout.addWidget(detail)
        return card

    def _notice_card(self, object_name: str, title: str, body: str) -> QFrame:
        card: QFrame = QFrame()
        card.setObjectName(object_name)
        card.setProperty("card", True)
        layout: QVBoxLayout = QVBoxLayout(card)
        layout.setContentsMargins(17, 14, 17, 15)
        layout.setSpacing(7)
        title_label: QLabel = QLabel(title)
        title_label.setObjectName("homeCardTitle")
        body_label: QLabel = QLabel(html.escape(body))
        body_label.setObjectName("homeNoticeBody")
        body_label.setWordWrap(True)
        body_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        layout.addWidget(title_label)
        layout.addWidget(body_label)
        layout.addStretch(1)
        return card

    # ------------------------------------------------------------------ 动作
    def _emit_open_auto(self) -> None:
        self.open_auto_requested.emit()

    def _emit_open_history(self) -> None:
        self.open_history_requested.emit()
