"""运行 ID 生成（UI 每次点击“开始”生成一个新 run_id）。"""

from __future__ import annotations

import uuid
from datetime import datetime


def new_run_id(now: datetime | None = None) -> str:
    """生成可读、按时间排序且不重复的运行 ID；``now`` 可注入用于测试。"""
    stamp: datetime = now if now is not None else datetime.now()
    return f"run-{stamp.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
