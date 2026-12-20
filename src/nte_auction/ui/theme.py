"""桌面界面主题：Fusion + 暖白/墨绿/珊瑚的紧凑浅色样式。"""

from __future__ import annotations

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

APP_STYLE_SHEET: str = """
* { outline: 0; }
QMainWindow, QWidget#appRoot { background: #F2F1EC; color: #1E3034; }
QWidget { color: #1E3034; font-size: 13px; }
QToolTip { background: #153B38; color: #FFFFFF; border: 1px solid #2F5A56; padding: 4px 6px; }

/* ── 顶部栏 ─────────────────────────────────────────────────── */
QFrame#appHeader {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 #113B37, stop:1 #1A514B);
    border: none;
}
QLabel#brandBadge {
    background: #D97052; color: #FFFFFF; border-radius: 8px;
    font-size: 17px; font-weight: 800;
}
QLabel#brandTitle { color: #FFFFFF; font-size: 18px; font-weight: 800; letter-spacing: 1px; }
QLabel#versionPill {
    background: rgba(255, 255, 255, 0.10); color: #E8F4F1;
    border: 1px solid rgba(255, 255, 255, 0.20); border-radius: 9px;
    padding: 2px 8px; font-size: 11px;
}
QWidget#appBody { background: #F2F1EC; }

/* ── 主页摘要 ───────────────────────────────────────────────── */
QLabel#homeSectionTitle, QLabel[role="sectionTitle"] {
    color: #173F3B; font-size: 15px; font-weight: 700;
}
QFrame#home_status_panel {
    background: #FFFFFF; border: 1px solid #DCE5E1; border-radius: 8px;
}
QLabel#homePill {
    border-radius: 8px; padding: 3px 9px; font-size: 11px; font-weight: 700;
}
QLabel#homePill[state="ok"] { background: #E2F2EB; color: #17604A; }
QLabel#homePill[state="warn"] { background: #FFF0DF; color: #9A5419; }
QLabel[role="statusValue"] { color: #1E3034; font-size: 13px; }

/* ── 一级标签 ───────────────────────────────────────────────── */
QTabWidget#mainTabs::pane {
    background: #FFFFFF; border: 1px solid #DCE5E1;
    border-radius: 10px; top: -1px;
}
QTabWidget#mainTabs QTabBar { background: transparent; }
QTabWidget#mainTabs QTabBar::tab {
    background: transparent; color: #536A6C; padding: 7px 22px;
    margin-right: 2px; font-size: 14px; border: none;
    border-top-left-radius: 8px; border-top-right-radius: 8px;
}
QTabWidget#mainTabs QTabBar::tab:selected {
    background: #FFFFFF; color: #0F5D57; font-weight: 700;
    border: 1px solid #DCE5E1; border-bottom: 1px solid #FFFFFF;
}
QTabWidget#mainTabs QTabBar::tab:hover:!selected { background: #E8EFEC; color: #234B48; }

/* ── 分组与表单 ─────────────────────────────────────────────── */
QFrame[card="true"] { background: #FFFFFF; border: 1px solid #DCE5E1; border-radius: 8px; }
QGroupBox {
    background: #FFFFFF; border: 1px solid #DCE5E1; border-radius: 6px;
    margin-top: 12px; padding: 9px 8px 5px 8px; font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: margin; subcontrol-position: top left;
    left: 8px; padding: 0 4px; color: #125C56; background: #FFFFFF;
    font-weight: 700; font-size: 12px;
}
QLabel[role="hint"] { color: #667879; font-size: 12px; }
QLabel[role="fieldTitle"] { color: #16514B; font-weight: 700; font-size: 12px; }
QLabel[role="description"] {
    color: #516668; font-size: 12px; background: #F6F9F8;
    border: 1px solid #E1EAE7; border-radius: 5px; padding: 2px 7px;
}
QLabel[role="error"], QLabel#auto_error_label, QLabel#error_label {
    color: #B3261E; font-size: 12px;
}
QLabel#auto_status_title_label { font-size: 16px; }
QLabel#auto_status_label { color: #0F5D57; font-size: 18px; font-weight: 800; }
QLabel#auto_round_label, QLabel#auto_saved_label, QLabel#auto_phase_label, QLabel#auto_end_reason_label { color: #315456; }
QLabel#auto_last_event_label { color: #3D5658; font-size: 12px; }
QLabel#auto_error_label {
    background: #FFF3F0; border: 1px solid #F0C9C2; border-radius: 5px; padding: 4px 7px;
}
QLabel#summary_label, QLabel#occurrences_label { color: #5B6F71; font-size: 12px; }

QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QDateEdit {
    background: #FFFFFF; color: #1E3034; border: 1px solid #C9D8D3;
    border-radius: 5px; padding: 2px 6px; min-height: 20px;
    selection-background-color: #BFE2DB; selection-color: #113B37;
}
QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QComboBox:hover, QDateEdit:hover { border-color: #9CBAB3; }
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QDateEdit:focus { border: 1px solid #0F766E; }
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled, QDateEdit:disabled {
    background: #F3F6F4; color: #8C9998; border-color: #E1E8E5;
}
QComboBox::drop-down, QDateEdit::drop-down { border: none; width: 20px; }
QComboBox QAbstractItemView {
    background: #FFFFFF; color: #1E3034; border: 1px solid #C9D8D3;
    selection-background-color: #D8EEE8; selection-color: #113B37; outline: 0;
}
QCheckBox, QRadioButton { spacing: 6px; color: #263E42; }
QCheckBox:disabled, QRadioButton:disabled { color: #93A09F; }
QCheckBox::indicator, QRadioButton::indicator { width: 14px; height: 14px; }
QListWidget, QTreeWidget, QListView {
    background: #FFFFFF; border: 1px solid #D5E0DC; border-radius: 5px;
    alternate-background-color: #F7FAF8; selection-background-color: #D8EEE8; selection-color: #113B37;
}
QListWidget::item, QTreeWidget::item { padding: 2px 4px; }

/* ── 按钮 ───────────────────────────────────────────────────── */
QPushButton, QToolButton {
    background: #FFFFFF; color: #234744; border: 1px solid #C6D5D0;
    border-radius: 5px; padding: 4px 11px; min-height: 18px;
}
QPushButton:hover, QToolButton:hover { background: #EDF5F2; border-color: #8DB5AD; }
QPushButton:pressed, QToolButton:pressed { background: #DCEBE7; }
QPushButton:disabled, QToolButton:disabled { background: #F2F5F4; color: #98A4A3; border-color: #E1E8E5; }
QPushButton:focus, QToolButton:focus { border: 1px solid #D97052; background: #FFF4EE; }
QToolButton[sectionToggle="true"] {
    text-align: left; background: #F3F8F6; color: #14524B;
    border: 1px solid #DCE5E1; border-radius: 6px;
    padding: 1px 8px; min-height: 18px; font-weight: 700;
}
QToolButton[sectionToggle="true"]:hover { background: #E8F2EF; border-color: #B9D2CC; }
QToolButton[helpIcon="true"] {
    background: #EAF3F0; color: #0F5D57; border: 1px solid #B9D2CC;
    border-radius: 10px; padding: 0px; font-size: 12px; font-weight: 800;
}
QToolButton[helpIcon="true"]:hover, QToolButton[helpIcon="true"]:focus {
    background: #0F5D57; color: #FFFFFF; border-color: #0F5D57;
}
QPushButton#auto_start_button, QPushButton#home_open_auto_button {
    background: #0F665F; color: #FFFFFF; border: 1px solid #0F665F; font-weight: 700; padding: 4px 14px;
}
QPushButton#auto_start_button:hover, QPushButton#home_open_auto_button:hover { background: #0C554F; border-color: #0C554F; }
QPushButton#auto_start_button:pressed, QPushButton#home_open_auto_button:pressed { background: #0A4944; }
QPushButton#auto_start_button:disabled { background: #AFC7C3; border-color: #AFC7C3; color: #F4F8F7; }
QPushButton#auto_start_button:focus, QPushButton#home_open_auto_button:focus,
QPushButton#query_button:focus { border: 1px solid #FFD2B8; }
QPushButton#auto_stop_button { background: #FFFFFF; color: #B23A2E; border: 1px solid #DEA69E; font-weight: 700; padding: 4px 14px; }
QPushButton#auto_stop_button:hover { background: #FFF1EE; border-color: #C77D72; }
QPushButton#auto_stop_button:disabled { background: #F4F6F5; color: #9BA6A4; border-color: #E1E7E5; }
QPushButton#auto_stop_button:focus { border: 1px solid #D97052; background: #FFF1EE; }
QPushButton#query_button, QPushButton#refresh_button { background: #0F665F; color: #FFFFFF; border-color: #0F665F; font-weight: 600; }
QPushButton#query_button:hover, QPushButton#refresh_button:hover { background: #0C554F; border-color: #0C554F; }
QPushButton#home_open_history_button { background: #FFFFFF; color: #0F5D57; border: 1px solid #8FB8B0; font-weight: 600; padding: 4px 14px; }
QPushButton#home_open_history_button:hover { background: #EEF6F3; border-color: #0F665F; }
QPushButton#previous_button:disabled, QPushButton#next_button:disabled { background: #F4F6F5; }

/* ── 嵌套标签（R1~R5） ──────────────────────────────────────── */
QTabWidget::pane { background: #FFFFFF; border: 1px solid #D9E4DF; border-radius: 6px; top: -1px; }
QTabWidget::tab-bar { left: 4px; }
QTabBar::tab {
    background: #EDF3F0; color: #3F585A; border: 1px solid #D9E4DF; border-bottom: none;
    border-top-left-radius: 5px; border-top-right-radius: 5px;
    padding: 4px 12px; margin-right: 2px;
}
QTabBar::tab:selected { background: #FFFFFF; color: #0F5D57; font-weight: 700; }
QTabBar::tab:hover:!selected { background: #E2EEEA; }

/* ── 滚动区、表格、详情 ────────────────────────────────────── */
QScrollArea { border: none; background: transparent; }
QScrollArea:focus { border: 1px solid #0F766E; border-radius: 6px; }
QScrollArea > QWidget > QWidget { background: transparent; }
QSplitter::handle { background: #E6ECE9; }
QSplitter::handle:horizontal { width: 4px; }
QSplitter::handle:vertical { height: 4px; }
QTableWidget {
    background: #FFFFFF; alternate-background-color: #F7FAF8; gridline-color: #E8EFEC;
    border: 1px solid #D9E4DF; border-radius: 6px;
    selection-background-color: #D6EEE8; selection-color: #103B37; outline: 0;
}
QTableWidget::item { padding: 2px 6px; }
QHeaderView::section {
    background: #EEF4F1; color: #345356; border: none;
    border-bottom: 1px solid #D5E2DD; border-right: 1px solid #E2EAE7;
    padding: 4px 6px; font-weight: 700;
}
QTableCornerButton::section { background: #EEF4F1; border: none; }
QTextBrowser {
    background: #FFFFFF; border: 1px solid #D9E4DF; border-radius: 6px;
    padding: 8px; font-size: 13px; selection-background-color: #CFEAE3; selection-color: #103B37;
}
QScrollBar:vertical { background: transparent; width: 9px; margin: 1px; }
QScrollBar::handle:vertical { background: #C2D2CE; min-height: 24px; border-radius: 3px; }
QScrollBar::handle:vertical:hover { background: #9DB8B2; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QScrollBar:horizontal { background: transparent; height: 9px; margin: 1px; }
QScrollBar::handle:horizontal { background: #C2D2CE; min-width: 24px; border-radius: 3px; }
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width: 0px; }
QStatusBar { background: #F2F1EC; color: #6C7C7C; }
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
