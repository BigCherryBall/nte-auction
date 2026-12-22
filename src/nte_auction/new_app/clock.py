"""新神经中枢的最小单调时钟实现。"""

from __future__ import annotations

import math
import time


class SystemClock:
    """生产时钟：单调计时 + 实际休眠；不依赖旧 ``automation`` 包。"""

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        if (
            not isinstance(seconds, (int, float))
            or isinstance(seconds, bool)
            or not math.isfinite(float(seconds))
            or float(seconds) < 0.0
        ):
            raise ValueError(f"sleep 秒数必须是非负有限数：{seconds!r}")
        time.sleep(float(seconds))


__all__: list[str] = ["SystemClock"]
