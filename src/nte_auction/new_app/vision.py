"""新神经中枢的真实只读视觉端口适配器。

本模块把现有只读感知能力接到两个导航视觉端口：

- ``NavigationLocalVisionPort``：``capture_frame()`` 抓单帧、``ocr`` 提供局部
  rec-only 读取；
- ``NavigationFullReadVisionPort``：``read_screen(image)`` 调用现有
  ``ReadOnlyInterpreter`` 做全图 OCR/解释，返回 ``ScreenRead``，**只应由
  ``PageNavigationInterpreter`` 的超时兜底注入并调用**。

具体接口：
- ``capture_frame()``：定位异环窗口后抓取一帧 1920×1080 客户区画面。要求窗口
  在前台且抓屏前后重新核对窗口状态；单次抓屏不等待整帧 ``stable``；
- ``ocr``：局部 rec-only 与全图解释共用的 ``OcrReader``（默认 ``RapidOcrReader``）；
- ``read_screen(image)``：调用现有 ``ReadOnlyInterpreter`` 做全图 OCR/解释，返回
  ``ScreenRead``，供超时全图锚点兜底使用。

本模块不发送任何点击/按键/滚动，不激活窗口，不修改旧 ``GameEye`` /
``LiveScreenObserver``，也不接入旧运行期流程。
"""

from __future__ import annotations

from PIL import Image

from nte_auction.perception.capture import (
    CaptureOutcome,
    CurrentWindowCheck,
    capture_client,
)
from nte_auction.perception.hud import ReadOnlyInterpreter, ScreenRead
from nte_auction.perception.ocr import OcrReader, RapidOcrReader
from nte_auction.perception.window import LocatedWindow, find_game_window


class LiveNavigationVision:
    """基于真实抓屏与 ``ReadOnlyInterpreter`` 的只读视觉端口实现。

    结构上同时满足 ``NavigationLocalVisionPort`` 与
    ``NavigationFullReadVisionPort``：``capture_frame`` 每次只抓一帧，
    ``frame_id`` / ``batch_id`` 随每次抓屏尝试递增；窗口定位或抓屏失败都转成
    ``CaptureOutcome.failure``，不向解释器抛出异常。``read_screen`` 的 OCR 异常
    仍向上抛出，由 ``PageNavigationInterpreter`` 统一转成 ``ERROR`` 等待结果。
    """

    _ocr: OcrReader
    _interpreter: ReadOnlyInterpreter
    _capture_seq: int

    def __init__(self, *, ocr: OcrReader | None = None) -> None:
        if ocr is not None and not isinstance(ocr, OcrReader):
            raise TypeError("ocr 必须是 OcrReader 或 None")
        resolved_ocr: OcrReader = ocr if ocr is not None else RapidOcrReader()
        self._ocr = resolved_ocr
        self._interpreter = ReadOnlyInterpreter(ocr=resolved_ocr)
        self._capture_seq = 0

    @property
    def ocr(self) -> OcrReader:
        """供页面网络局部锚点 rec-only 使用的共享 OCR 读取器。"""
        return self._ocr

    def capture_frame(self) -> CaptureOutcome:
        """单次抓屏；不等待整帧稳定，任何抓屏失败都返回失败结果。"""
        try:
            window: LocatedWindow | None = find_game_window()
        except Exception as exc:
            return CaptureOutcome.failure(
                f"查找异环游戏窗口失败：{type(exc).__name__}: {exc}"
            )
        if window is None:
            return CaptureOutcome.failure("未找到异环游戏窗口")

        self._capture_seq += 1
        try:
            return capture_client(
                window,
                frame_id=self._capture_seq,
                batch_id=self._capture_seq,
                require_foreground=True,
                validate_current=CurrentWindowCheck.ALWAYS,
            )
        except Exception as exc:
            return CaptureOutcome.failure(
                f"抓屏异常：{type(exc).__name__}: {exc}",
                window=window,
            )

    def read_screen(self, image: Image.Image) -> ScreenRead:
        """对单帧执行全图 OCR/解释；仅供状态机超时兜底注入使用。"""
        return self._interpreter.interpret(image)


__all__: list[str] = ["LiveNavigationVision"]
