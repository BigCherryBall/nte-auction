"""新神经中枢的最小单调时钟实现。"""

from __future__ import annotations

import math
import time
from datetime import datetime, timezone


class SystemClock:
    """生产时钟：单调计时 + UTC 墙钟 + 实际休眠；不依赖旧 ``automation`` 包。"""

    def monotonic(self) -> float:
        return time.monotonic()

    def utc_now(self) -> datetime:
        return datetime.now(timezone.utc)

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
