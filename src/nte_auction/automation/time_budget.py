"""单调时钟与硬截止时间（可选步骤预算/保留出价时间）。"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from .ports import ClockPort


@dataclass(frozen=True, slots=True)
class TimeBudget:
    """围绕一个绝对单调时钟截止时间的只读预算视图。"""

    clock: ClockPort
    deadline: float

    def __post_init__(self) -> None:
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
            not isinstance(estimated_seconds, float)
            or not math.isfinite(estimated_seconds)
            or estimated_seconds < 0.0
        ):
            raise ValueError("estimated_seconds 必须是非负有限 float")
        if (
            not isinstance(reserve_seconds, float)
            or not math.isfinite(reserve_seconds)
            or reserve_seconds < 0.0
        ):
            raise ValueError("reserve_seconds 必须是非负有限 float")
        return self.remaining_seconds > estimated_seconds + reserve_seconds


class SystemClock:
    """生产时钟：单调计时 + UTC 墙钟 + 实际休眠。"""

    def monotonic(self) -> float:
        return time.monotonic()

    def utc_now(self) -> datetime:
        return datetime.now(timezone.utc)

    def sleep(self, seconds: float) -> None:
        if seconds < 0.0:
            raise ValueError("sleep 秒数不能为负")
        time.sleep(seconds)
