"""线程安全的停止信号；只停自动操作，不自动执行 ESC/退出。"""

from __future__ import annotations

import threading


class StopToken:
    """可由 UI 线程请求、由中枢轮询的停止标记。"""

    _requested: bool
    _lock: threading.Lock

    def __init__(self) -> None:
        self._requested = False
        self._lock = threading.Lock()

    def request(self) -> None:
        with self._lock:
            self._requested = True

    def is_requested(self) -> bool:
        with self._lock:
            return self._requested
