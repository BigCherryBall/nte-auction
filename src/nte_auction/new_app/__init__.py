"""新神经中枢（new_app）：与旧 ``app`` 并存的独立实现。

阶段 3.1：骨架 + 真实只读视觉端口 + 只读页面诊断；
阶段 3.2：只读业务观察层 + 手部业务固定动作层；
阶段 3.3：独立动作账本/策略/状态机 + 完整流程引擎 + 会话/会话工厂兼容层。

硬边界：不导入、不修改旧 ``app``/旧 ``automation``/旧 ``GameEye``/旧 ``GameHand``；
页面跳转统一走独立 ``navigation`` 静态页面网络；旧中枢验收后彻底删除，本包只依赖
纯工具/感知/共享领域数据与 navigation。
"""

from .actions import FixedActionRun
from .clock import SystemClock
from .engine import NewAppEngine
from .environment import NewAppEnvironment
from .hand import BusinessHand
from .ledger import ActionLedgerError, NewAppActionLedger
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
from .paths import NewAppPaths
from .ports import (
    BiddingPort,
    EnvironmentPort,
    GameStorePort,
    MonotonicClockPort,
    RuntimeClockPort,
    StopPort,
    ValuationPort,
)
from .session import (
    ModelAssemblyPort,
    NewAppRunSession,
    NewAppSessionFactory,
)
from .setup import (
    NewAppSetupController,
    SetupFailure,
    SetupOutcome,
    SetupStopped,
)
from .stop import StopFlag
from .vision import LiveNavigationVision

__all__: list[str] = [
    "ActionLedgerError",
    "BiddingPort",
    "BusinessCapturePort",
    "BusinessHand",
    "BusinessObserver",
    "EnvironmentPort",
    "FixedActionRun",
    "GameStorePort",
    "HomeReading",
    "LiveBusinessCapture",
    "LiveNavigationVision",
    "ModelAssemblyPort",
    "MonotonicClockPort",
    "NewAppActionLedger",
    "NewAppEngine",
    "NewAppEnvironment",
    "NewAppPaths",
    "NewAppRunSession",
    "NewAppSessionFactory",
    "NewAppSetupController",
    "PanelActionKind",
    "PanelReading",
    "QuickPanelReading",
    "ReportHudReading",
    "RoundHudReading",
    "RuntimeClockPort",
    "SettlementHudReading",
    "SetupFailure",
    "SetupOutcome",
    "SetupStopped",
    "StopFlag",
    "StopPort",
    "SystemClock",
    "ValuationPort",
    "classify_panel_action_text",
]
