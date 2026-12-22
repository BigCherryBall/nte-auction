"""新神经中枢自己的最小端口协议。

只描述能力，不依赖旧 ``app``/旧 ``automation`` 流程；旧 ``ClockPort``、
``StopToken`` 等对象在结构上也可直接注入。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from nte_auction.perception.capture import CaptureOutcome


@runtime_checkable
class MonotonicClockPort(Protocol):
    """单调时钟与休眠；手部动作、观察层与导航解释器共用。"""

    def monotonic(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


@runtime_checkable
class StopPort(Protocol):
    """停止请求检查；固定动作开始前只检查一次。"""

    def is_requested(self) -> bool: ...


@runtime_checkable
class BusinessCapturePort(Protocol):
    """业务观察层所需的稳定抓屏能力（只读，不含 OCR/输入）。"""

    def begin_batch(self) -> int:
        """分配一个新的批次号（网格三页等跨帧组合共用同一批次）。"""
        ...

    def capture_stable(
        self,
        *,
        roi: tuple[int, int, int, int] | None = None,
    ) -> CaptureOutcome:
        """自动分配新批次抓取一对画面并判定是否稳定。"""
        ...

    def capture_stable_in_batch(
        self,
        batch_id: int,
        *,
        roi: tuple[int, int, int, int] | None = None,
    ) -> CaptureOutcome:
        """在指定批次内抓取一对画面并判定是否稳定。"""
        ...


__all__: list[str] = [
    "BusinessCapturePort",
    "MonotonicClockPort",
    "StopPort",
]
