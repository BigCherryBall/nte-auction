"""RapidOCR 封装：全图检测识别 token 与固定区域 rec-only 文本。

设计要点：

- 坐标一律是 1920×1080 设计像素；输入图像必须已是 1920×1080 客户区，本模块不缩放。
- 每次引擎调用都显式传 ``use_det`` / ``use_cls`` / ``use_rec``：
  RapidOCR 3.x 的 ``__call__`` 会把参数写回引擎状态，省略参数会沿用上一次的
  模式（例如 rec-only 后全图调用漏检）。
- 第三方返回值是弱类型（可能是 None、缺字段、长度不一致）；在入口
  :func:`tokens_from_detection` 里校验并转换为 :class:`OcrToken`。
- 同一引擎的调用用锁串行化；rec-only 与全图识别共用一个引擎。
"""

from __future__ import annotations

import math
import re
import threading
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, TypedDict, runtime_checkable

from PIL import Image

DESIGN_WIDTH: int = 1920
DESIGN_HEIGHT: int = 1080

_WHITESPACE_RE: re.Pattern[str] = re.compile(r"\s+")


class OcrError(RuntimeError):
    """OCR 层错误的公共基类。"""


class OcrUnavailableError(OcrError):
    """OCR 依赖缺失、模型加载失败或引擎初始化失败。"""


class OcrExecutionError(OcrError):
    """OCR 引擎调用失败，或返回的结果结构不符合预期。"""


def _require_int(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{name} 必须是 int：{value!r}")


@dataclass(frozen=True, slots=True)
class OcrRegion:
    """1920×1080 设计像素坐标的半开矩形（x0/y0 含，x1/y1 不含）。

    与 ``frame.PixelRect``（x/y/width/height）分开命名，避免两个坐标系类型混用。
    """

    x0: int
    y0: int
    x1: int
    y1: int

    def __post_init__(self) -> None:
        _require_int("OcrRegion.x0", self.x0)
        _require_int("OcrRegion.y0", self.y0)
        _require_int("OcrRegion.x1", self.x1)
        _require_int("OcrRegion.y1", self.y1)
        if self.x0 < 0 or self.y0 < 0:
            raise ValueError(f"OcrRegion 左上角必须非负：({self.x0}, {self.y0})")
        if self.x1 <= self.x0 or self.y1 <= self.y0:
            raise ValueError(
                f"OcrRegion 需满足 x1>x0 且 y1>y0：({self.x0}, {self.y0}, {self.x1}, {self.y1})"
            )

    @property
    def width(self) -> int:
        return self.x1 - self.x0

    @property
    def height(self) -> int:
        return self.y1 - self.y0


@dataclass(frozen=True, slots=True)
class OcrToken:
    """一行 OCR 结果；坐标是 1920×1080 设计像素的轴对齐外接框。"""

    text: str
    confidence: float
    x0: int
    y0: int
    x1: int
    y1: int

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise ValueError(f"OcrToken.text 必须是 str：{self.text!r}")
        if not isinstance(self.confidence, (int, float)) or isinstance(self.confidence, bool):
            raise ValueError(f"OcrToken.confidence 必须是数值：{self.confidence!r}")
        confidence: float = float(self.confidence)
        if not math.isfinite(confidence) or confidence < 0.0 or confidence > 1.0:
            raise ValueError(f"OcrToken.confidence 必须在 [0, 1]：{self.confidence!r}")
        _require_int("OcrToken.x0", self.x0)
        _require_int("OcrToken.y0", self.y0)
        _require_int("OcrToken.x1", self.x1)
        _require_int("OcrToken.y1", self.y1)
        if self.x0 < 0 or self.y0 < 0:
            raise ValueError(f"OcrToken 坐标必须非负：({self.x0}, {self.y0})")
        if self.x1 < self.x0 or self.y1 < self.y0:
            raise ValueError(
                f"OcrToken 需满足 x1>=x0 且 y1>=y0：({self.x0}, {self.y0}, {self.x1}, {self.y1})"
            )

    @property
    def width(self) -> int:
        return self.x1 - self.x0

    @property
    def height(self) -> int:
        return self.y1 - self.y0

    @property
    def center_x(self) -> float:
        return (self.x0 + self.x1) / 2.0

    @property
    def center_y(self) -> float:
        return (self.y0 + self.y1) / 2.0


@runtime_checkable
class RawOcrTexts(Protocol):
    """RapidOCR 识别结果的弱类型契约：只保证 txts/scores 字段存在。"""

    txts: Sequence[str] | None
    scores: Sequence[float] | None


@runtime_checkable
class RawOcrDetection(RawOcrTexts, Protocol):
    """全图检测结果：在 txts/scores 之外还应有 boxes。"""

    boxes: Sequence[Sequence[Sequence[float]]] | None


class OcrEngine(Protocol):
    """引擎可调用契约（RapidOCR 3.x 的 ``__call__`` 形状）。"""

    def __call__(
        self,
        image: Image.Image,
        *,
        use_det: bool,
        use_cls: bool,
        use_rec: bool,
    ) -> RawOcrTexts | None: ...


# RapidOCR(params=...) 的键名带点，只能用函数式 TypedDict 声明。
# 值与 vendor/ocr.py 相同：压低日志、关闭内置竖向内边距、单线程推理。
_RapidOcrParams = TypedDict(
    "_RapidOcrParams",
    {
        "Global.log_level": str,
        "Global.use_vertical_padding": bool,
        "EngineConfig.onnxruntime.intra_op_num_threads": int,
        "EngineConfig.onnxruntime.inter_op_num_threads": int,
    },
)

RAPIDOCR_PARAMS: _RapidOcrParams = {
    "Global.log_level": "warning",
    "Global.use_vertical_padding": False,
    "EngineConfig.onnxruntime.intra_op_num_threads": 1,
    "EngineConfig.onnxruntime.inter_op_num_threads": 1,
}


def _normalize_ocr_text(text: str) -> str:
    normalized: str = unicodedata.normalize("NFKC", text)
    return _WHITESPACE_RE.sub(" ", normalized).strip()


def _box_bounds(box: Sequence[Sequence[float]]) -> tuple[int, int, int, int] | None:
    """把 4 点多边形框转成整数外接框；结构异常返回 None。"""
    xs: list[float] = []
    ys: list[float] = []
    try:
        for point in box:
            xs.append(float(point[0]))
            ys.append(float(point[1]))
    except (TypeError, IndexError, ValueError):
        return None
    if not xs or not ys:
        return None
    for value in xs:
        if not math.isfinite(value):
            return None
    for value in ys:
        if not math.isfinite(value):
            return None
    x0: int = max(0, int(round(min(xs))))
    y0: int = max(0, int(round(min(ys))))
    x1: int = max(0, int(round(max(xs))))
    y1: int = max(0, int(round(max(ys))))
    return (x0, y0, x1, y1)


def tokens_from_detection(
    result: RawOcrDetection, *, min_confidence: float = 0.0
) -> tuple[OcrToken, ...]:
    """把 RapidOCR 的弱类型全图结果转成按 (y0, x0) 排序的 OcrToken。

    处理：txts/scores/boxes 为 None、三者长度不一致、单条框/置信度非法。
    缺 boxes 的条目跳过（不能凭空给坐标）；缺 score 的条目置信度记 0。
    """
    txts: Sequence[str] | None = result.txts
    boxes: Sequence[Sequence[Sequence[float]]] | None = result.boxes
    scores: Sequence[float] | None = result.scores
    if txts is None or boxes is None:
        return ()
    texts: tuple[str, ...] = tuple(txts)
    tokens: list[OcrToken] = []
    count: int = min(len(texts), len(boxes))
    for index in range(count):
        raw_text: str = texts[index]
        if not isinstance(raw_text, str):
            continue
        text: str = raw_text.strip()
        if not text:
            continue
        bounds: tuple[int, int, int, int] | None = _box_bounds(boxes[index])
        if bounds is None:
            continue
        x0, y0, x1, y1 = bounds
        confidence: float = 0.0
        if scores is not None and index < len(scores):
            try:
                confidence: float = float(scores[index])
            except (TypeError, ValueError):
                confidence: float = 0.0
            if not math.isfinite(confidence):
                confidence: float = 0.0
            confidence: float = min(1.0, max(0.0, confidence))
        if confidence < min_confidence:
            continue
        try:
            token: OcrToken = OcrToken(
                text=text,
                confidence=confidence,
                x0=x0,
                y0=y0,
                x1=x1,
                y1=y1,
            )
        except ValueError:
            continue
        tokens.append(token)
    tokens.sort(key=lambda token: (token.y0, token.x0))
    return tuple(tokens)


def _texts_from_result(result: RawOcrTexts | None) -> tuple[str, ...]:
    """提取 rec-only 结果的非空文本；结构异常时抛 OcrExecutionError。"""
    if result is None:
        return ()
    if not isinstance(result, RawOcrTexts):
        raise OcrExecutionError(
            f"OCR 返回值缺少 txts/scores 字段：{type(result).__name__}"
        )
    txts: Sequence[str] | None = result.txts
    if txts is None:
        return ()
    if isinstance(txts, str):
        single: str = txts.strip()
        return (single,) if single else ()
    texts: list[str] = []
    for raw_text in txts:
        if not isinstance(raw_text, str):
            continue
        text: str = raw_text.strip()
        if text:
            texts.append(text)
    return tuple(texts)


class OcrReader(ABC):
    """眼睛使用的 OCR 读取接口（便于测试替换为假实现）。"""

    @abstractmethod
    def read_image(self, image: Image.Image) -> tuple[OcrToken, ...]:
        """全图检测 + 识别，返回按 y/x 排序的 token。"""

    @abstractmethod
    def read_region(self, image: Image.Image, region: OcrRegion) -> str:
        """裁剪固定区域并 rec-only，返回规范化文本；空结果返回空串。"""

    def read_regions(
        self, image: Image.Image, regions: Mapping[str, OcrRegion]
    ) -> dict[str, str]:
        """按名字批量读固定区域；每个区域独立 rec-only。"""
        texts: dict[str, str] = {}
        for name, region in regions.items():
            texts[name] = self.read_region(image, region)
        return texts


class RapidOcrReader(OcrReader):
    """RapidOCR 3.x 的线程安全封装（全图检测识别 + 单行 rec-only）。"""

    def __init__(
        self,
        engine: OcrEngine | None = None,
        *,
        min_confidence: float = 0.0,
    ) -> None:
        if not isinstance(min_confidence, (int, float)) or isinstance(min_confidence, bool):
            raise ValueError(f"min_confidence 必须是数值：{min_confidence!r}")
        if not math.isfinite(float(min_confidence)) or not 0.0 <= float(min_confidence) <= 1.0:
            raise ValueError(f"min_confidence 必须在 [0, 1]：{min_confidence!r}")
        self._engine: OcrEngine | None = engine
        self._min_confidence: float = float(min_confidence)
        self._lock: threading.Lock = threading.Lock()

    def _create_engine(self) -> OcrEngine:
        """延迟导入并创建 RapidOCR；失败抛 OcrUnavailableError。"""
        try:
            from rapidocr import RapidOCR
        except ImportError as exc:
            raise OcrUnavailableError(
                "没有安装 OCR 依赖 rapidocr；请在项目虚拟环境中安装 rapidocr 与 onnxruntime"
            ) from exc
        engine: OcrEngine | None = None
        try:
            engine: OcrEngine | None = RapidOCR(params=RAPIDOCR_PARAMS)
        except Exception as exc:
            raise OcrUnavailableError(f"RapidOCR 初始化失败：{exc}") from exc
        return engine

    def _ensure_engine_locked(self) -> OcrEngine:
        if self._engine is None:
            self._engine = self._create_engine()
        return self._engine

    def _call_engine(
        self,
        image: Image.Image,
        *,
        use_det: bool,
        use_cls: bool,
        use_rec: bool,
    ) -> RawOcrTexts | None:
        """串行调用引擎，并强制三个模式参数每次都显式给出。"""
        with self._lock:
            try:
                engine: OcrEngine = self._ensure_engine_locked()
            except OcrError:
                raise
            except Exception as exc:
                raise OcrUnavailableError(f"OCR 引擎不可用：{exc}") from exc
            try:
                return engine(image, use_det=use_det, use_cls=use_cls, use_rec=use_rec)
            except OcrError:
                raise
            except Exception as exc:
                raise OcrExecutionError(f"RapidOCR 调用失败：{exc}") from exc

    @staticmethod
    def _as_rgb(image: Image.Image) -> Image.Image:
        if not isinstance(image, Image.Image):
            raise TypeError(f"OCR 输入必须是 PIL.Image.Image：{type(image).__name__}")
        if image.mode == "RGB":
            return image
        return image.convert("RGB")

    def read_image(self, image: Image.Image) -> tuple[OcrToken, ...]:
        working: Image.Image = self._as_rgb(image)
        result: RawOcrTexts | None = self._call_engine(
            working, use_det=True, use_cls=True, use_rec=True
        )
        if result is None:
            return ()
        if not isinstance(result, RawOcrDetection):
            raise OcrExecutionError(
                "全图 OCR 结果缺少 boxes 字段（引擎可能仍停留于 rec-only 模式）"
            )
        return tokens_from_detection(result, min_confidence=self._min_confidence)

    def read_region(self, image: Image.Image, region: OcrRegion) -> str:
        working: Image.Image = self._as_rgb(image)
        left: int = max(0, region.x0)
        top: int = max(0, region.y0)
        right: int = min(working.width, region.x1)
        bottom: int = min(working.height, region.y1)
        if right <= left or bottom <= top:
            return ""
        crop: Image.Image = working.crop((left, top, right, bottom))
        result: RawOcrTexts | None = self._call_engine(
            crop, use_det=False, use_cls=False, use_rec=True
        )
        texts: tuple[str, ...] = _texts_from_result(result)
        if not texts:
            return ""
        return _normalize_ocr_text(" ".join(texts))
