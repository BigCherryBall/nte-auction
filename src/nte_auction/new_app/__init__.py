"""新神经中枢（new_app）：与旧 ``app`` 并存的独立实现。

阶段 3.1 已提供包骨架、真实只读视觉适配器与只读页面诊断入口；阶段 3.2 增加
新中枢自己的只读业务观察层与手部业务固定动作层：

- 只依赖独立 ``navigation``、纯工具/感知/共享领域数据，不导入、不修改旧
  ``app``/旧 ``automation``/旧 ``GameEye``/旧 ``GameHand``；
- 页面跳转统一走 ``navigation`` 的静态 ``ActionSpec``，手部层只做非页面跳转的
  固定业务动作并返回回执，不自行写动作账本；
- 尚未实现新流程/引擎/会话与入口切换，不接入旧运行期路径。

详细边界与使用方式见同目录 ``README.md``。
"""

from .actions import FixedActionRun
from .clock import SystemClock
from .hand import BusinessHand
from .observer import (
    BusinessCapturePort,
    BusinessObserver,
    HomeReading,
    LiveBusinessCapture,
    PanelActionKind,
    PanelReading,
    QuickPanelReading,
    ReportHudReading,
    RoundHudReading,
    SettlementHudReading,
    classify_panel_action_text,
)
from .ports import MonotonicClockPort, StopPort
from .vision import LiveNavigationVision

__all__: list[str] = [
    "BusinessCapturePort",
    "BusinessHand",
    "BusinessObserver",
    "FixedActionRun",
    "HomeReading",
    "LiveBusinessCapture",
    "LiveNavigationVision",
    "MonotonicClockPort",
    "PanelActionKind",
    "PanelReading",
    "QuickPanelReading",
    "ReportHudReading",
    "RoundHudReading",
    "SettlementHudReading",
    "StopPort",
    "SystemClock",
    "classify_panel_action_text",
]
