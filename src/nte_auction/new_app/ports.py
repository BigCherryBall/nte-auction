"""新神经中枢自己的最小端口协议。

只描述能力，不依赖旧 ``app``/旧 ``automation`` 流程；旧 ``ClockPort``、
``StopToken`` 等对象在结构上也可直接注入。
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable

from nte_auction.domain.config import RunConfig
from nte_auction.domain.observations import PreflightReport, SaveResult
from nte_auction.domain.records import GameRecord
from nte_auction.models.bidding import BiddingModelInput, BiddingModelOutput
from nte_auction.models.valuation.contracts import (
    EstimationModelInput,
    EstimationModelOutput,
)
from nte_auction.perception.capture import CaptureOutcome


@runtime_checkable
class MonotonicClockPort(Protocol):
    """单调时钟与休眠；手部动作、观察层与导航解释器共用。"""

    def monotonic(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


@runtime_checkable
class RuntimeClockPort(MonotonicClockPort, Protocol):
    """运行时完整时钟：单调计时/休眠 + UTC 墙钟（记录/事件时间戳）。"""

    def utc_now(self) -> datetime: ...


@runtime_checkable
class StopPort(Protocol):
    """停止请求检查；固定动作开始前只检查一次。"""

    def is_requested(self) -> bool: ...


@runtime_checkable
class EnvironmentPort(Protocol):
    """运行前只读环境预检。"""

    def preflight(self, config: RunConfig) -> PreflightReport: ...


@runtime_checkable
class ValuationPort(Protocol):
    """估价模型端口（实际模型只要提供 forward 即可）。"""

    def forward(self, model_input: EstimationModelInput) -> EstimationModelOutput: ...


@runtime_checkable
class BiddingPort(Protocol):
    """出价模型端口（实际模型只要提供 forward 即可）。"""

    def forward(self, model_input: BiddingModelInput) -> BiddingModelOutput: ...


@runtime_checkable
class GameStorePort(Protocol):
    """对局历史库保存端口。"""

    def save_game(self, record: GameRecord) -> SaveResult: ...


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
    "BiddingPort",
    "BusinessCapturePort",
    "EnvironmentPort",
    "GameStorePort",
    "MonotonicClockPort",
    "RuntimeClockPort",
    "StopPort",
    "ValuationPort",
]
