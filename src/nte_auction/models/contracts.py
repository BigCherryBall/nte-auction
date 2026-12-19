"""模型共享契约：场地 Buff 与全局回合定义。

这些定义被估价模型与出价模型共同使用，避免出价模型反向依赖估价模块内部。
估价契约 ``nte_auction.models.valuation.contracts`` 继续导出同名对象以保持兼容。
"""

from __future__ import annotations

from enum import Enum

MIN_ROUND: int = 1
MAX_ROUND: int = 6

# 各回合的拿下系数（R5/R6 为价高者得，系数 1.0）。
ROUND_FACTORS: tuple[float, ...] = (2.0, 1.6, 1.3, 1.1, 1.0, 1.0)


class FieldBuff(Enum):
    """场地 Buff 枚举（游戏内场地条件，整局游戏级信息）。"""

    STANDARD = "标准对局"
    DARK = "天黑了"
    ONE_INTEL = "一首情报"
    PURPLE_DOUBLE = "加倍！"
    GOLD_DOUBLE = "加倍！！！"
    SHINING_HEART = "闪耀之心"
    WELFARE = "福利多多"
