"""全局滚轮约束：可调值控件不响应滚轮，滚轮始终交给所在滚动区。

Qt 的 ``QAbstractSpinBox``、``QComboBox``、``QTabBar`` 默认会把滚轮当成
增减数值/切换选项。用户只想滚动页面，因此这里在应用级事件过滤器里拦截这些
控件（含它们内部的文本编辑器）收到的滚轮事件，并把它转发给最近的外层
``QAbstractScrollArea``；不在滚动区内时直接丢弃，绝不修改控件值。
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QTabBar,
    QWidget,
)

_WHEEL_ADJUSTABLE: tuple[type[QWidget], ...] = (
    QAbstractSpinBox,
    QComboBox,
    QTabBar,
)

# 用模块级列表保活事件过滤器（QObject 的 Python 重写方法需要 Python 包装存活）。
_INSTALLED: list[tuple[QApplication, "WheelGuard"]] = []


def _adjustable_host(widget: QObject) -> QWidget | None:
    """返回接收滚轮事件的可调值控件；内部编辑器等子控件也归到宿主控件。"""
    current: QWidget | None = widget if isinstance(widget, QWidget) else None
    while current is not None:
        if isinstance(current, _WHEEL_ADJUSTABLE):
            return current
        if isinstance(current, QAbstractScrollArea):
            return None
        current = current.parentWidget()
    return None


def _enclosing_scroll_area(widget: QWidget) -> QAbstractScrollArea | None:
    current: QWidget | None = widget.parentWidget()
    while current is not None:
        if isinstance(current, QAbstractScrollArea):
            return current
        current = current.parentWidget()
    return None


class WheelGuard(QObject):
    """应用级事件过滤器：拦截可调值控件的滚轮并转交页面滚动区。"""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() is not QEvent.Type.Wheel:
            return False
        host: QWidget | None = _adjustable_host(watched)
        if host is None:
            return False
        area: QAbstractScrollArea | None = _enclosing_scroll_area(host)
        if area is not None:
            # 原样转发给滚动区 viewport，保留像素/角度增量与修饰键语义。
            QApplication.sendEvent(area.viewport(), event)
        event.accept()
        return True


def ensure_wheel_guard(app: QApplication) -> WheelGuard:
    """幂等安装应用级滚轮约束；入口、主窗口与独立页面均可安全调用。"""
    for installed_app, guard in _INSTALLED:
        if installed_app is app:
            return guard
    guard = WheelGuard(app)
    app.installEventFilter(guard)
    _INSTALLED.append((app, guard))
    return guard
