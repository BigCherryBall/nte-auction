"""新神经中枢的单调时钟截止时间预算视图。"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .ports import MonotonicClockPort


@dataclass(frozen=True, slots=True)
class TimeBudget:
    """围绕一个绝对单调时钟截止时间的只读预算视图。"""

    clock: MonotonicClockPort
    deadline: float

    def __post_init__(self) -> None:
        if not isinstance(self.clock, MonotonicClockPort):
            raise ValueError("TimeBudget.clock 必须是 MonotonicClockPort")
        if not isinstance(self.deadline, float) or not math.isfinite(self.deadline):
            raise ValueError("TimeBudget.deadline 必须是有限 float")

    @property
    def remaining_seconds(self) -> float:
        return max(0.0, self.deadline - self.clock.monotonic())

    @property
    def expired(self) -> bool:
        return self.clock.monotonic() >= self.deadline

    def can_afford(
        self,
        estimated_seconds: float,
        reserve_seconds: float,
    ) -> bool:
        """是否能在为后续必做步骤留足 ``reserve_seconds`` 后做可选步骤。"""
        if (
            not isinstance(estimated_seconds, (int, float))
            or isinstance(estimated_seconds, bool)
            or not math.isfinite(float(estimated_seconds))
            or float(estimated_seconds) < 0.0
        ):
            raise ValueError("estimated_seconds 必须是非负有限数")
        if (
            not isinstance(reserve_seconds, (int, float))
            or isinstance(reserve_seconds, bool)
            or not math.isfinite(float(reserve_seconds))
            or float(reserve_seconds) < 0.0
        ):
            raise ValueError("reserve_seconds 必须是非负有限数")
        return self.remaining_seconds > float(estimated_seconds) + float(reserve_seconds)


__all__: list[str] = ["TimeBudget"]
