"""价值分布视图：潜力价与下行风险的摘要近似。"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from nte_auction.models.valuation.contracts import ValueDistribution

_ZERO: Decimal = Decimal(0)
_ONE: Decimal = Decimal(1)


@dataclass(frozen=True, slots=True)
class ValueView:
    """对估价输出的 ``ValueDistribution`` 的只读视图。"""

    distribution: ValueDistribution

    @property
    def mean(self) -> int:
        return self.distribution.mean

    @property
    def potential_price(self) -> int:
        """第一版“仓库潜力价”口径：p90。"""
        return self.distribution.p90

    def loss_probability(self, bid: int) -> Decimal:
        """用分位数分段线性插值近似 ``P(V < bid)``（仅诊断/平手参考）。

        这是摘要分布带来的近似，不是真实尾部概率：
        - 分位点 ``p10..p90`` 之间按线性 CDF 插值；
        - p10 以下用 (0, 0) 到 (p10, 0.10) 的线性段；
        - p90 以上的尾部用相等宽度的最后一段延伸到概率 1；
        - 分位数完全退化（p10 == p90）时按阶跃近似。
        """
        distribution: ValueDistribution = self.distribution
        if distribution.p10 == distribution.p90:
            return _ZERO if bid <= distribution.p10 else _ONE
        if bid <= 0:
            return _ZERO

        tail_width: int = distribution.p90 - distribution.p75
        if tail_width < 1:
            tail_width = 1
        raw_points: tuple[tuple[int, Decimal], ...] = (
            (0, Decimal("0")),
            (distribution.p10, Decimal("0.10")),
            (distribution.p25, Decimal("0.25")),
            (distribution.p50, Decimal("0.50")),
            (distribution.p75, Decimal("0.75")),
            (distribution.p90, Decimal("0.90")),
            (distribution.p90 + tail_width, Decimal("1")),
        )
        points: list[tuple[int, Decimal]] = []
        for x, probability in raw_points:
            if points and points[-1][0] == x:
                points[-1] = (x, probability)
            else:
                points.append((x, probability))

        previous_x: int = points[0][0]
        previous_probability: Decimal = points[0][1]
        for x, probability in points[1:]:
            if bid <= x:
                width: int = x - previous_x
                if width <= 0:
                    return probability
                fraction: Decimal = Decimal(bid - previous_x) / Decimal(width)
                return previous_probability + (probability - previous_probability) * fraction
            previous_x = x
            previous_probability = probability
        return _ONE
