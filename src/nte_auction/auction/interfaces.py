"""层间接口规范（Protocol）：只定义"可替换件"的形状。

当前有两个正式扩展点：
1. OpponentPolicy —— 对手行为族。默认实现是参数化心理学模板（opponents.py）；
   未来从日志学习的行为预测器（GBDT/小 NN）只要实现同样接口即可无缝替换。
2. 说明：信念层（BeliefState）与决策层（DecisionEngine）暂不抽象成 Protocol，
   因为目前只有一种"正确"实现（粒子滤波 / 蒙特卡洛前瞻）；等出现第二种实现
   再抽象，避免为抽象而抽象。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from .opponents import OppState  # 仅用于类型标注（不产生循环依赖：opponents 不 import 本模块）


@runtime_checkable
class OpponentPolicy(Protocol):
    """一种对手行为族：给定局面状态，能采样出价、给出出价概率密度。"""

    name: str

    def center(self, st: OppState) -> float:
        """该行为族的中心出价（用于展示/预案）。"""
        ...

    def logpdf(self, st: OppState, bid: int) -> float:
        """log P(出价=bid | 类型, 状态)，供类型后验的贝叶斯更新使用。"""
        ...

    def sample(self, st: OppState, rng) -> int:
        """按该行为族采样一个出价。"""
        ...
