"""新神经中枢自己的线程安全停止标记；只停自动操作，不自动执行 ESC/退出。"""

from __future__ import annotations

import threading


class StopFlag:
    """可由 UI 线程请求、由中枢轮询的停止标记；结构上满足 ``StopPort``。"""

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


__all__: list[str] = ["StopFlag"]
