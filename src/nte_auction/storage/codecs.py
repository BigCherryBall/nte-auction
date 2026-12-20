"""存储边界的稳定编码：枚举字符串、时间戳、精确数值与 SQLite 绑定参数。

历史库不保存 Python 枚举序号；所有枚举按自身稳定 ``value`` 存文本。
SQLite 绑定参数统一为 ``str`` 或 ``None``，读取端再用显式类型检查还原：
- 整数按十进制文本绑定到 INTEGER，进入前显式校验 signed 64-bit 范围；越界拒绝，
  不让 SQLite 静默转成 REAL 丢精度；
- 浮点按 ``float.hex()`` 精确文本存 TEXT、``float.fromhex()`` 原样还原（含 -0.0、
  次正规数），不依赖 SQLite 的十进制解析/REAL 亲和性。
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from enum import Enum

MIN_SQLITE_INT: int = -(2**63)
MAX_SQLITE_INT: int = 2**63 - 1


class InfoKind(Enum):
    """``round_infos.kind`` 的稳定存储码；与估价模型契约的 8 个情报类一一对应。"""

    TOTAL_COUNT = "total_count"
    TIER_COUNT = "tier_count"
    TIER_SET_COUNT = "tier_set_count"
    TOTAL_CELLS = "total_cells"
    TIER_CELLS = "tier_cells"
    TIER_SUM = "tier_sum"
    TIER_AVG = "tier_avg"
    CELLS_AVG = "cells_avg"


def encode_timestamp(value: datetime, *, field_name: str) -> str:
    """把带时区的 datetime 规范成 UTC、微秒固定宽度的 ISO 文本。

    固定宽度与 ``+00:00`` 后缀保证文本排序等价于时间排序，可直接用于范围筛选和
    最近 N 局淘汰。无时区的 datetime 有歧义，在写端明确拒绝。
    """
    if not isinstance(value, datetime):
        raise ValueError(f"{field_name} 必须是 datetime：{value!r}")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} 必须带时区：{value!r}")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def encode_int(value: int) -> str:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"整数编码需要 int：{value!r}")
    if not MIN_SQLITE_INT <= value <= MAX_SQLITE_INT:
        raise ValueError(
            f"整数超出 SQLite signed 64-bit 范围：{value!r}；请在领域边界拒绝这些值"
        )
    return str(value)


def encode_float(value: float) -> str:
    """用 ``float.hex()`` 保留全部 IEEE-754 bits；读端 ``float.fromhex()`` 精确还原。"""
    if not isinstance(value, float) or not math.isfinite(value):
        raise ValueError(f"浮点编码需要有限 float：{value!r}")
    return value.hex()


def encode_bool(value: bool) -> str:
    return "1" if value else "0"


def encode_enum(value: Enum) -> str:
    return value.value
