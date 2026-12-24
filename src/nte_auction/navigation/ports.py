"""导航层运行所需的小型只读端口。

端口只描述能力，不提供真实抓屏/OCR/输入副作用；现有 ``ClockPort`` /
``StopToken`` 等实现可在结构上直接注入。真实视觉适配器与 GUI 输入守卫由调用方
在后续接线阶段组装，本包核心模块只依赖这些最小契约。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from PIL import Image

from nte_auction.perception.capture import CaptureOutcome
from nte_auction.perception.hud import ScreenRead
from nte_auction.perception.ocr import OcrReader


@runtime_checkable
class NavigationClockPort(Protocol):
    """解释器与元动作执行器所需的单调时钟与休眠。"""

    def monotonic(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


@runtime_checkable
class NavigationStopPort(Protocol):
    """停止检查；现有 ``StopToken`` 结构上满足。"""

    def is_requested(self) -> bool: ...


@runtime_checkable
class NavigationLocalVisionPort(Protocol):
    """页面导航正常等待所需的只读局部视觉端口。

    真实环境适配器应保证 ``capture_frame`` 是单次抓屏（不等待整帧稳定），
    ``ocr`` 用于局部锚点 rec-only；本端口不包含全屏 OCR 能力。
    """

    @property
    def ocr(self) -> OcrReader:
        """供局部锚点 rec-only 使用的 OCR 读取器。"""
        ...

    def capture_frame(self) -> CaptureOutcome:
        """单次抓取一帧 1920×1080 客户区画面。"""
        ...


@runtime_checkable
class NavigationFullReadVisionPort(Protocol):
    """仅用于页面等待超时兜底的全屏只读视觉端口。"""

    def read_screen(self, image: Image.Image) -> ScreenRead:
        """对一帧图像执行全图 OCR/解释，得到完整 ``ScreenRead``。"""
        ...


__all__: list[str] = [
    "NavigationClockPort",
    "NavigationFullReadVisionPort",
    "NavigationLocalVisionPort",
    "NavigationStopPort",
]
