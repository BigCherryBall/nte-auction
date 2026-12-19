"""神经中枢（automation）：纯策略、状态机、安全动作账本与时间预算。

当前阶段不依赖真实窗口/OCR/数据库：具体眼睛、手、模型、存储与时钟通过
``automation.ports`` 注入，测试使用脚本化假实现。
"""

from .action_ledger import ActionLedgerError, JsonActionLedger
from .engine import AutomationEngine
from .stop import StopToken
from .time_budget import SystemClock, TimeBudget

__all__: list[str] = [
    "ActionLedgerError",
    "AutomationEngine",
    "JsonActionLedger",
    "StopToken",
    "SystemClock",
    "TimeBudget",
]
