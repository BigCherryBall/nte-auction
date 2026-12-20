"""手（`agent`）：P4 的窗口守卫、输入原语与固定页面操作。

本包只执行固定动作并返回 ``InputReceipt``；不读屏、不判断成功、不等待页面、
不自动重试。会话/回合编排、超时与安全门属于 ``automation``；页面识别属于
``perception``。详细标定与实机边界见 ``agent/README.md``。
"""

from __future__ import annotations

from .hand import GameHand
from .input import (
    ActionRun,
    GuardedInput,
    InputDriver,
    InputDriverError,
    MonotonicClock,
    PrimitiveResult,
    SystemClock,
    Win32InputDriver,
)
from .layout import (
    CALIBRATION_VERSION,
    DEFAULT_CALIBRATION,
    DESIGN_HEIGHT,
    DESIGN_SIZE,
    DESIGN_WIDTH,
    CalibrationProfile,
    ClientSize,
    DesignPoint,
    GridScrollTarget,
    UiTarget,
)
from .window import (
    AgentPlatformError,
    GAME_PROCESS_NAME,
    GAME_TITLE_KEYWORD,
    GuardBlocker,
    GuardCheck,
    ScreenPoint,
    ScreenTarget,
    Win32WindowBackend,
    WindowBackend,
    WindowGuard,
    WindowIdentity,
    WindowSnapshot,
    design_to_screen,
    ensure_dpi_awareness,
)

__all__: list[str] = [
    "ActionRun",
    "AgentPlatformError",
    "CALIBRATION_VERSION",
    "CalibrationProfile",
    "ClientSize",
    "DEFAULT_CALIBRATION",
    "DESIGN_HEIGHT",
    "DESIGN_SIZE",
    "DESIGN_WIDTH",
    "DesignPoint",
    "GAME_PROCESS_NAME",
    "GAME_TITLE_KEYWORD",
    "GameHand",
    "GridScrollTarget",
    "GuardBlocker",
    "GuardCheck",
    "GuardedInput",
    "InputDriver",
    "InputDriverError",
    "MonotonicClock",
    "PrimitiveResult",
    "ScreenPoint",
    "ScreenTarget",
    "SystemClock",
    "UiTarget",
    "Win32InputDriver",
    "Win32WindowBackend",
    "WindowBackend",
    "WindowGuard",
    "WindowIdentity",
    "WindowSnapshot",
    "design_to_screen",
    "ensure_dpi_awareness",
]
