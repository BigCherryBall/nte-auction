"""P0-1a 临时 legacy 全屏读取器：仅回合/举报使用，P0-1b 删除。

本模块是全屏 OCR 在 new_app 业务观察层的唯一临时残留：

- 回合 HUD、举报 HUD 尚缺少完整固定行区域标定；
- P0-1b 接入局部 ``RoundHudLocalReader`` / ``ReportHudLocalReader`` 后，
  连同本模块一起删除；
- 禁止其它业务读取新增对本模块的调用。
"""

from __future__ import annotations

from PIL import Image

from nte_auction.perception.hud import ReadOnlyInterpreter, ScreenRead
from nte_auction.perception.ocr import OcrReader


class LegacyFullScreenReader:
    """P0-1a 临时全屏读取器；只供回合/举报读取委托。"""

    _interpreter: ReadOnlyInterpreter

    def __init__(self, *, ocr: OcrReader) -> None:
        if not isinstance(ocr, OcrReader):
            raise TypeError("ocr 必须是 OcrReader")
        self._interpreter = ReadOnlyInterpreter(ocr=ocr)

    def read_screen(self, image: Image.Image) -> ScreenRead:
        """对单帧执行全屏 OCR/解释（legacy，P0-1b 删除）。"""
        return self._interpreter.interpret(image)


__all__: list[str] = ["LegacyFullScreenReader"]
