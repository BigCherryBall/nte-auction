"""桌面界面主题：Fusion 风格 + 暖白底/墨绿主色/珊瑚强调的浅色样式。"""

from __future__ import annotations

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

APP_STYLE_SHEET: str = """
* {
    outline: 0;
}
QMainWindow, QWidget#appRoot {
    background: #F2F0EA;
    color: #1E3034;
}
QWidget {
    color: #1E3034;
    font-size: 13px;
}
QToolTip {
    background: #153B38;
    color: #FFFFFF;
    border: 1px solid #2F5A56;
    padding: 6px 8px;
}

/* ── 顶部品牌栏 ─────────────────────────────────────────────── */
QFrame#appHeader {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #113B37, stop:0.58 #164A45, stop:1 #1C5750);
    border: none;
}
QLabel#brandBadge {
    background: #D97052;
    color: #FFFFFF;
    border-radius: 14px;
    font-size: 24px;
    font-weight: 800;
    padding: 0px;
}
QLabel#brandTitle {
    color: #FFFFFF;
    font-size: 24px;
    font-weight: 800;
    letter-spacing: 1px;
}
QLabel#brandSubtitle {
    color: #B9D4CF;
    font-size: 12px;
}
QLabel#versionPill, QLabel#phasePill {
    background: rgba(255, 255, 255, 0.10);
    color: #E8F4F1;
    border: 1px solid rgba(255, 255, 255, 0.20);
    border-radius: 11px;
    padding: 5px 12px;
    font-size: 12px;
}
QLabel#phasePill {
    color: #FFE5CE;
    border-color: rgba(255, 196, 137, 0.45);
}

QWidget#appBody {
    background: #F2F0EA;
}
QLabel#appFooter {
    color: #7A8888;
    font-size: 11px;
}

/* ── 主界面 ─────────────────────────────────────────────────── */
QFrame#homeHero {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 #EAF5F1, stop:0.58 #F4FAF8, stop:1 #FBF4EB);
    border: 1px solid #D4E8E2;
    border-radius: 14px;
}
QLabel#homeKicker {
    color: #C05F43;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 1px;
}
QLabel#homeTitle {
    color: #123F3B;
    font-size: 26px;
    font-weight: 800;
}
QLabel#homeLead {
    color: #4A6465;
    font-size: 13px;
}
QFrame#homeHeroStats {
    background: rgba(255, 255, 255, 0.72);
    border: 1px solid rgba(197, 223, 215, 0.9);
    border-radius: 11px;
}
QLabel#homeStatValue {
    color: #0F665F;
    font-size: 20px;
    font-weight: 800;
}
QLabel#homeStatLabel {
    color: #5B7273;
    font-size: 12px;
}
QLabel#homeSectionTitle {
    color: #173F3B;
    font-size: 16px;
    font-weight: 800;
}
QLabel#homeSectionSubtitle {
    color: #748585;
    font-size: 12px;
}
QFrame[card="true"] {
    background: #FFFFFF;
    border: 1px solid #DDE7E3;
    border-radius: 11px;
}
QLabel#homeCardTitle {
    color: #153F3B;
    font-size: 14px;
    font-weight: 700;
}
QLabel#homePill {
    border-radius: 9px;
    padding: 3px 9px;
    font-size: 11px;
    font-weight: 700;
}
QLabel#homePill[state="ok"] {
    background: #E2F2EB;
    color: #17604A;
}
QLabel#homePill[state="warn"] {
    background: #FFF0DF;
    color: #9A5419;
}
QLabel#homePill[state="neutral"] {
    background: #EDF1F0;
    color: #506364;
}
QLabel#homeCardBody {
    color: #3B5557;
    font-size: 12px;
}
QLabel#homeCardMuted {
    color: #728283;
    font-size: 12px;
}
QLabel#homeNoticeBody {
    color: #52696A;
    font-size: 12px;
    line-height: 1.35;
}

/* ── 一级标签：白色卡片面板 ─────────────────────────────────── */
QTabWidget#mainTabs::pane {
    background: #FFFFFF;
    border: 1px solid #DCE5E1;
    border-radius: 14px;
    top: -2px;
}
QTabWidget#mainTabs QTabBar {
    background: transparent;
}
QTabWidget#mainTabs QTabBar::tab {
    background: transparent;
    color: #536A6C;
    padding: 11px 28px;
    margin-right: 6px;
    font-size: 15px;
    border: none;
    border-top-left-radius: 10px;
    border-top-right-radius: 10px;
}
QTabWidget#mainTabs QTabBar::tab:selected {
    background: #FFFFFF;
    color: #0F5D57;
    font-weight: 700;
    border: 1px solid #DCE5E1;
    border-bottom: 1px solid #FFFFFF;
}
QTabWidget#mainTabs QTabBar::tab:hover:!selected {
    background: #E8EFEC;
    color: #234B48;
}
QTabWidget#mainTabs QTabBar:focus {
    background: #FFF4EE;
    border-radius: 8px;
}

/* ── 通用分组与表单 ─────────────────────────────────────────── */
QGroupBox {
    background: #FFFFFF;
    border: 1px solid #DCE5E1;
    border-radius: 10px;
    margin-top: 16px;
    padding: 15px 14px 12px 14px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 12px;
    padding: 0 6px;
    color: #125C56;
    background: #FFFFFF;
    font-weight: 700;
    font-size: 13px;
}
QGroupBox::indicator {
    width: 13px;
    height: 13px;
}
QLabel {
    background: transparent;
}
QLabel[role="hint"], QLabel[role="muted"] {
    color: #667879;
    font-size: 12px;
}
QLabel[role="sectionTitle"] {
    color: #173F3B;
    font-size: 15px;
    font-weight: 700;
}
QLabel[role="error"], QLabel#auto_error_label, QLabel#error_label {
    color: #B3261E;
    font-size: 12px;
}
QLabel#auto_status_label {
    color: #123F3B;
    font-size: 17px;
    font-weight: 800;
}
QLabel#auto_round_label, QLabel#auto_saved_label {
    color: #35595A;
}
QLabel#auto_last_event_label {
    color: #3D5658;
    font-size: 12px;
}
QLabel#summary_label, QLabel#occurrences_label {
    color: #5B6F71;
    font-size: 12px;
}

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QDateEdit {
    background: #FFFFFF;
    color: #1E3034;
    border: 1px solid #C9D8D3;
    border-radius: 6px;
    padding: 5px 8px;
    min-height: 22px;
    selection-background-color: #BFE2DB;
    selection-color: #113B37;
}
QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QComboBox:hover, QDateEdit:hover {
    border-color: #9CBAB3;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QDateEdit:focus {
    border: 1px solid #0F766E;
}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled, QDateEdit:disabled {
    background: #F3F6F4;
    color: #8C9998;
    border-color: #E1E8E5;
}
QComboBox::drop-down, QDateEdit::drop-down {
    border: none;
    width: 24px;
}
QComboBox QAbstractItemView {
    background: #FFFFFF;
    color: #1E3034;
    border: 1px solid #C9D8D3;
    selection-background-color: #D8EEE8;
    selection-color: #113B37;
    outline: 0;
}
QCheckBox, QRadioButton {
    spacing: 7px;
    color: #263E42;
}
QCheckBox:disabled, QRadioButton:disabled {
    color: #93A09F;
}
QCheckBox::indicator, QRadioButton::indicator {
    width: 15px;
    height: 15px;
}
QListWidget, QTreeWidget, QListView {
    background: #FFFFFF;
    border: 1px solid #D5E0DC;
    border-radius: 6px;
    alternate-background-color: #F7FAF8;
    selection-background-color: #D8EEE8;
    selection-color: #113B37;
}
QListWidget::item, QTreeWidget::item {
    padding: 3px 5px;
}

/* ── 按钮 ────────────────────────────────────────────────────── */
QPushButton, QToolButton {
    background: #FFFFFF;
    color: #234744;
    border: 1px solid #C6D5D0;
    border-radius: 7px;
    padding: 7px 15px;
    min-height: 20px;
}
QPushButton:hover, QToolButton:hover {
    background: #EDF5F2;
    border-color: #8DB5AD;
}
QPushButton:pressed, QToolButton:pressed {
    background: #DCEBE7;
}
QPushButton:disabled, QToolButton:disabled {
    background: #F2F5F4;
    color: #98A4A3;
    border-color: #E1E8E5;
}
QPushButton:focus, QToolButton:focus {
    border: 2px solid #D97052;
    background: #FFF4EE;
}
QCheckBox:focus, QRadioButton:focus {
    background: #FFF4EE;
    border-radius: 4px;
}
QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QLineEdit:focus, QDateEdit:focus {
    border: 2px solid #0F766E;
}
QTableWidget:focus, QTextBrowser:focus, QListWidget:focus {
    border: 2px solid #0F766E;
}
QPushButton#auto_start_button, QPushButton#home_open_auto_button {
    background: #0F665F;
    color: #FFFFFF;
    border: 1px solid #0F665F;
    font-weight: 700;
    padding: 10px 24px;
}
QPushButton#auto_start_button:hover, QPushButton#home_open_auto_button:hover {
    background: #0C554F;
    border-color: #0C554F;
}
QPushButton#auto_start_button:pressed, QPushButton#home_open_auto_button:pressed {
    background: #0A4944;
}
QPushButton#auto_start_button:disabled {
    background: #AFC7C3;
    border-color: #AFC7C3;
    color: #F4F8F7;
}
QPushButton#auto_start_button:focus, QPushButton#home_open_auto_button:focus,
QPushButton#query_button:focus, QPushButton#refresh_button:focus {
    border: 2px solid #FFD2B8;
    background: #0C554F;
    color: #FFFFFF;
}
QPushButton#auto_stop_button {
    background: #FFFFFF;
    color: #B23A2E;
    border: 1px solid #DEA69E;
    font-weight: 700;
    padding: 10px 24px;
}
QPushButton#auto_stop_button:hover {
    background: #FFF1EE;
    border-color: #C77D72;
}
QPushButton#auto_stop_button:disabled {
    background: #F4F6F5;
    color: #9BA6A4;
    border-color: #E1E7E5;
}
QPushButton#auto_stop_button:focus {
    border: 2px solid #D97052;
    background: #FFF1EE;
}
QPushButton#query_button, QPushButton#refresh_button {
    background: #0F665F;
    color: #FFFFFF;
    border-color: #0F665F;
    font-weight: 600;
}
QPushButton#query_button:hover, QPushButton#refresh_button:hover {
    background: #0C554F;
    border-color: #0C554F;
}
QPushButton#home_open_history_button {
    background: #FFFFFF;
    color: #0F5D57;
    border: 1px solid #8FB8B0;
    font-weight: 600;
    padding: 10px 24px;
}
QPushButton#home_open_history_button:hover {
    background: #EEF6F3;
    border-color: #0F665F;
}
QPushButton#home_open_history_button:focus {
    border: 2px solid #D97052;
    background: #FFF4EE;
}
QPushButton#previous_button:disabled, QPushButton#next_button:disabled {
    background: #F4F6F5;
}

/* ── 嵌套标签（道具页/高级参数/历史子页） ───────────────────── */
QTabWidget::pane {
    background: #FFFFFF;
    border: 1px solid #D9E4DF;
    border-radius: 8px;
    top: -1px;
}
QTabWidget::tab-bar {
    left: 6px;
}
QTabBar::tab {
    background: #EDF3F0;
    color: #3F585A;
    border: 1px solid #D9E4DF;
    border-bottom: none;
    border-top-left-radius: 7px;
    border-top-right-radius: 7px;
    padding: 7px 16px;
    margin-right: 3px;
}
QTabBar::tab:selected {
    background: #FFFFFF;
    color: #0F5D57;
    font-weight: 700;
}
QTabBar::tab:hover:!selected {
    background: #E2EEEA;
}
QTabBar:focus {
    background: #FFF4EE;
    border-radius: 6px;
}

/* ── 滚动区 / 分隔条 ─────────────────────────────────────────── */
QScrollArea {
    border: none;
    background: transparent;
}
QScrollArea:focus {
    border: 2px solid #0F766E;
    border-radius: 8px;
}
QScrollArea > QWidget > QWidget {
    background: transparent;
}
QSplitter::handle {
    background: #E6ECE9;
}
QSplitter::handle:horizontal {
    width: 5px;
}
QSplitter::handle:vertical {
    height: 5px;
}

/* ── 表格 / 文本浏览 ────────────────────────────────────────── */
QTableWidget {
    background: #FFFFFF;
    alternate-background-color: #F7FAF8;
    gridline-color: #E8EFEC;
    border: 1px solid #D9E4DF;
    border-radius: 7px;
    selection-background-color: #D6EEE8;
    selection-color: #103B37;
    outline: 0;
}
QTableWidget::item {
    padding: 6px 8px;
}
QHeaderView::section {
    background: #EEF4F1;
    color: #345356;
    border: none;
    border-bottom: 1px solid #D5E2DD;
    border-right: 1px solid #E2EAE7;
    padding: 8px 10px;
    font-weight: 700;
}
QTableCornerButton::section {
    background: #EEF4F1;
    border: none;
}
QTextBrowser {
    background: #FFFFFF;
    border: 1px solid #D9E4DF;
    border-radius: 7px;
    padding: 10px;
    font-size: 13px;
    selection-background-color: #CFEAE3;
    selection-color: #103B37;
}
QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 2px 0 2px 0;
}
QScrollBar::handle:vertical {
    background: #C2D2CE;
    min-height: 28px;
    border-radius: 4px;
}
QScrollBar::handle:vertical:hover {
    background: #9DB8B2;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0px;
}
QScrollBar:horizontal {
    background: transparent;
    height: 10px;
    margin: 0 2px 0 2px;
}
QScrollBar::handle:horizontal {
    background: #C2D2CE;
    min-width: 28px;
    border-radius: 4px;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0px;
}
QStatusBar {
    background: #F2F0EA;
    color: #6C7C7C;
}
"""


def apply_theme(app: QApplication) -> None:
    """应用 Fusion 风格、中文字体回退链与全局 QSS（仅入口/截图脚本调用）。"""
    if not isinstance(app, QApplication):
        raise TypeError("app 必须是 QApplication")
    app.setStyle("Fusion")
    font: QFont = QFont()
    font.setFamilies(
        [
            "Microsoft YaHei UI",
            "Microsoft YaHei",
            "Segoe UI",
            "Noto Sans CJK SC",
            "sans-serif",
        ]
    )
    font.setPointSize(10)
    app.setFont(font)
    app.setStyleSheet(APP_STYLE_SHEET)
