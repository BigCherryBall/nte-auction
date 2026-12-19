"""帧、画质与 1920×1080 归一化坐标映射。

本模块只做纯数据处理，不接触窗口、不抓屏、不发送输入：

- 设计坐标固定为 1920×1080；归一化输出必为该尺寸的 RGB 图像。
- 归一化采用标准 cover（等比缩放 + 居中裁剪）：
  ``scale = min(content_w / 1920, content_h / 1080)`` 是设计像素到截图
  （以及屏幕）像素的缩放。客户区内容完整保留，只裁掉多出的上下或左右边，
  不拉伸。``view_rect`` 是实际用于归一化的裁剪区域，必落在 ``content_rect`` 内。
- 设计 → 截图：``image_x = view_rect.x + design_x * scale``（y 同理），
  结果四舍五入到整数像素；截图 → 设计是它的逆变换（保留小数）。整数取整
  误差不超过 0.5 截图/屏幕像素。
- 截图 ↔ 屏幕：``screen = client_origin + (image - content_rect.origin)``。
  也就是客户区左上角在截图里是 ``content_rect`` 的左上角，在桌面屏幕上是
  ``client_origin``。抓屏本身就是客户区时 ``content_rect=(0, 0, w, h)``，
  即 ``screen = client_origin + image``。
- ``client_origin`` 为 None 时，任何屏幕换算都会抛出 ``FrameCoordinateError``，
  绝不猜测窗口在桌面上的位置。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

from PIL import Image

DESIGN_WIDTH: int = 1920
DESIGN_HEIGHT: int = 1080


class FrameCoordinateError(ValueError):
    """帧坐标换算失败：缺少 ``client_origin`` 或换算结果落到了非法像素位置。"""


def _require_int(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{name} 必须是 int：{value!r}")


def _require_finite_float(name: str, value: float) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} 必须是有限数值：{value!r}")
    if not math.isfinite(float(value)):
        raise ValueError(f"{name} 必须是有限数值：{value!r}")


def _round_half_up(value: float) -> int:
    """浮点像素坐标取整（0.5 向上）；负值保留负号，交给负坐标检查拒绝。"""
    return math.floor(value + 0.5)


def _pixel_point_or_raise(x: int, y: int, context: str) -> PixelPoint:
    if x < 0 or y < 0:
        raise FrameCoordinateError(
            f"{context} 映射到非法负像素：({x}, {y})"
        )
    return PixelPoint(x, y)


@dataclass(frozen=True, slots=True)
class PixelPoint:
    """整数像素坐标；x、y 必须非负。

    当前不支持负坐标的多显示器布局：桌面屏幕左上角为 (0, 0)。这只是本阶段
    对 Windows 定位结果的限制，若窗口在左侧副屏会显式失败而不是拿到错坐标。
    """

    x: int
    y: int

    def __post_init__(self) -> None:
        _require_int("PixelPoint.x", self.x)
        _require_int("PixelPoint.y", self.y)
        if self.x < 0 or self.y < 0:
            raise ValueError(f"PixelPoint 坐标必须非负：({self.x}, {self.y})")


@dataclass(frozen=True, slots=True)
class PixelSize:
    """像素尺寸；宽高必须为正整数。"""

    width: int
    height: int

    def __post_init__(self) -> None:
        _require_int("PixelSize.width", self.width)
        _require_int("PixelSize.height", self.height)
        if self.width <= 0 or self.height <= 0:
            raise ValueError(f"PixelSize 宽高必须为正：{self.width}×{self.height}")


@dataclass(frozen=True, slots=True)
class PixelRect:
    """整数像素矩形（x, y 为左上角，宽高为正）。

    截图内坐标使用左闭右开语义（``right`` / ``bottom`` 为右下边界，不含）；
    屏幕坐标同样用 x、y 表示左上角，要求非负。
    """

    x: int
    y: int
    width: int
    height: int

    def __post_init__(self) -> None:
        _require_int("PixelRect.x", self.x)
        _require_int("PixelRect.y", self.y)
        _require_int("PixelRect.width", self.width)
        _require_int("PixelRect.height", self.height)
        if self.x < 0 or self.y < 0:
            raise ValueError(f"PixelRect 左上角必须非负：({self.x}, {self.y})")
        if self.width <= 0 or self.height <= 0:
            raise ValueError(
                f"PixelRect 宽高必须为正：{self.width}×{self.height}"
            )

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    @property
    def size(self) -> PixelSize:
        return PixelSize(self.width, self.height)

    @property
    def center_x(self) -> float:
        return self.x + self.width / 2.0

    @property
    def center_y(self) -> float:
        return self.y + self.height / 2.0

    def contains_rect(self, other: PixelRect) -> bool:
        """``other`` 是否完全落在本矩形内（含共享边界，左闭右开）。"""
        return (
            other.x >= self.x
            and other.y >= self.y
            and other.right <= self.right
            and other.bottom <= self.bottom
        )


@dataclass(frozen=True, slots=True)
class DesignPoint:
    """1920×1080 设计坐标（浮点，允许落在设计画布边界或略超出）。"""

    x: float
    y: float

    def __post_init__(self) -> None:
        _require_finite_float("DesignPoint.x", self.x)
        _require_finite_float("DesignPoint.y", self.y)
        object.__setattr__(self, "x", float(self.x))
        object.__setattr__(self, "y", float(self.y))


class FrameSource(Enum):
    """帧的来源；``UNKNOWN`` 用于调用方直接构造而未声明来源的帧。"""

    UNKNOWN = "unknown"
    SCREEN = "screen"
    FILE = "file"


@dataclass(frozen=True, slots=True)
class FrameQuality:
    """一帧的可信度标记；默认值表示一次正常的前台稳定抓屏。"""

    window_ok: bool = True
    foreground: bool = True
    stable: bool = True
    notes: tuple[str, ...] = ()
    source: FrameSource = FrameSource.UNKNOWN

    def __post_init__(self) -> None:
        for name, value in (
            ("window_ok", self.window_ok),
            ("foreground", self.foreground),
            ("stable", self.stable),
        ):
            if not isinstance(value, bool):
                raise ValueError(f"FrameQuality.{name} 必须是 bool：{value!r}")
        if not isinstance(self.notes, tuple):
            raise ValueError("FrameQuality.notes 必须是 tuple[str, ...]")
        for note in self.notes:
            if not isinstance(note, str) or not note.strip():
                raise ValueError(f"FrameQuality.notes 元素必须是非空 str：{note!r}")
        if not isinstance(self.source, FrameSource):
            raise ValueError(f"FrameQuality.source 必须是 FrameSource：{self.source!r}")

    @property
    def is_trustworthy(self) -> bool:
        """窗口正常、前台且稳定时，才可据此做任何判断或动作。"""
        return self.window_ok and self.foreground and self.stable


def cover_view_rect(content_rect: PixelRect) -> PixelRect:
    """返回 ``content_rect`` 内居中的 16:9 cover 裁剪区域（整数像素）。

    ``scale = min(w / 1920, h / 1080)``；裁剪尺寸为 ``round(1920 * scale)`` ×
    ``round(1080 * scale)``（向上至少 1 像素，且不超过 content）。因为源与目标
    宽高比可能有整数舍入误差，非 16:9 的奇数尺寸最多有约 0.5 px 的居中/尺寸
    偏差；所有常规分辨率（含 16:9、16:10、21:9、4:3）均为精确的 16:9 裁剪。
    """
    if not isinstance(content_rect, PixelRect):
        raise ValueError("cover_view_rect 需要 PixelRect")
    scale: float = min(
        content_rect.width / DESIGN_WIDTH,
        content_rect.height / DESIGN_HEIGHT,
    )
    view_width: int = max(
        1, min(content_rect.width, round(DESIGN_WIDTH * scale))
    )
    view_height: int = max(
        1, min(content_rect.height, round(DESIGN_HEIGHT * scale))
    )
    x: int = content_rect.x + (content_rect.width - view_width) // 2
    y: int = content_rect.y + (content_rect.height - view_height) // 2
    return PixelRect(x, y, view_width, view_height)


@dataclass(frozen=True, slots=True)
class FrameTransform:
    """1080p 设计坐标 ↔ 原截图坐标 ↔ 桌面屏幕坐标的双向映射。

    字段：
    - ``source_size``：原始截图尺寸；
    - ``content_rect``：客户区在原始截图中的位置；
    - ``view_rect``：实际用于归一化的裁剪区域（位于原截图坐标，必在 content 内）；
    - ``scale``：设计像素 → 截图/屏幕像素的缩放（cover 的逆缩放，见模块说明）；
    - ``client_origin``：客户区左上角在桌面屏幕的坐标；None 时禁止屏幕换算。
    """

    source_size: PixelSize
    content_rect: PixelRect
    view_rect: PixelRect
    scale: float
    client_origin: PixelPoint | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.source_size, PixelSize):
            raise ValueError("FrameTransform.source_size 必须是 PixelSize")
        if not isinstance(self.content_rect, PixelRect):
            raise ValueError("FrameTransform.content_rect 必须是 PixelRect")
        if not isinstance(self.view_rect, PixelRect):
            raise ValueError("FrameTransform.view_rect 必须是 PixelRect")
        if self.client_origin is not None and not isinstance(
            self.client_origin, PixelPoint
        ):
            raise ValueError("FrameTransform.client_origin 必须是 PixelPoint 或 None")
        _require_finite_float("FrameTransform.scale", self.scale)
        if float(self.scale) <= 0.0:
            raise ValueError(f"FrameTransform.scale 必须为正：{self.scale!r}")

        source_rect: PixelRect = PixelRect(
            0, 0, self.source_size.width, self.source_size.height
        )
        if not source_rect.contains_rect(self.content_rect):
            raise ValueError(
                f"content_rect {self.content_rect!r} 超出源图 {source_rect!r}"
            )
        if not self.content_rect.contains_rect(self.view_rect):
            raise ValueError(
                f"view_rect {self.view_rect!r} 必须位于 content_rect "
                f"{self.content_rect!r} 内"
            )

        cover_scale: float = min(
            self.content_rect.width / DESIGN_WIDTH,
            self.content_rect.height / DESIGN_HEIGHT,
        )
        if not math.isclose(float(self.scale), cover_scale, rel_tol=1e-6, abs_tol=1e-9):
            raise ValueError(
                f"scale={self.scale!r} 与 content_rect 的 cover 缩放 "
                f"{cover_scale!r} 不一致"
            )
        if (
            abs(self.view_rect.width - DESIGN_WIDTH * self.scale) > 1.0
            or abs(self.view_rect.height - DESIGN_HEIGHT * self.scale) > 1.0
        ):
            raise ValueError(
                f"view_rect {self.view_rect!r} 的尺寸与 scale={self.scale!r} 不匹配"
            )
        if (
            abs(self.view_rect.center_x - self.content_rect.center_x) > 1.0
            or abs(self.view_rect.center_y - self.content_rect.center_y) > 1.0
        ):
            raise ValueError(
                f"view_rect {self.view_rect!r} 必须在 content_rect "
                f"{self.content_rect!r} 内居中"
            )

    @classmethod
    def for_content(
        cls,
        source_size: PixelSize,
        content_rect: PixelRect,
        *,
        client_origin: PixelPoint | None = None,
    ) -> FrameTransform:
        """由源图尺寸和客户区位置构造标准 cover 变换。"""
        if not isinstance(source_size, PixelSize):
            raise ValueError("FrameTransform.for_content 需要 PixelSize")
        if not isinstance(content_rect, PixelRect):
            raise ValueError("FrameTransform.for_content 需要 PixelRect")
        scale: float = min(
            content_rect.width / DESIGN_WIDTH,
            content_rect.height / DESIGN_HEIGHT,
        )
        view_rect: PixelRect = cover_view_rect(content_rect)
        return cls(
            source_size=source_size,
            content_rect=content_rect,
            view_rect=view_rect,
            scale=scale,
            client_origin=client_origin,
        )

    def _require_client_origin(self) -> PixelPoint:
        origin: PixelPoint | None = self.client_origin
        if origin is None:
            raise FrameCoordinateError(
                "FrameTransform.client_origin 为 None，无法换算桌面屏幕坐标；"
                "请在 normalize_frame/load_frame_file 中提供 client_origin"
                "（客户区左上角在桌面屏幕的坐标）"
            )
        return origin

    def design_to_image(self, point: DesignPoint) -> PixelPoint:
        """设计坐标 → 原始截图像素坐标（四舍五入到整数像素）。"""
        if not isinstance(point, DesignPoint):
            raise ValueError("design_to_image 需要 DesignPoint")
        image_x: int = _round_half_up(self.view_rect.x + point.x * self.scale)
        image_y: int = _round_half_up(self.view_rect.y + point.y * self.scale)
        return _pixel_point_or_raise(image_x, image_y, "design_to_image")

    def image_to_design(self, point: PixelPoint) -> DesignPoint:
        """原始截图像素坐标 → 设计坐标（保留小数，可取到 view 外的边距）。"""
        if not isinstance(point, PixelPoint):
            raise ValueError("image_to_design 需要 PixelPoint")
        design_x: float = (point.x - self.view_rect.x) / self.scale
        design_y: float = (point.y - self.view_rect.y) / self.scale
        return DesignPoint(design_x, design_y)

    def image_to_screen(self, point: PixelPoint) -> PixelPoint:
        """原始截图像素坐标 → 桌面屏幕像素坐标（要求 client_origin 已提供）。"""
        if not isinstance(point, PixelPoint):
            raise ValueError("image_to_screen 需要 PixelPoint")
        origin: PixelPoint = self._require_client_origin()
        screen_x: int = origin.x + point.x - self.content_rect.x
        screen_y: int = origin.y + point.y - self.content_rect.y
        return _pixel_point_or_raise(screen_x, screen_y, "image_to_screen")

    def screen_to_image(self, point: PixelPoint) -> PixelPoint:
        """桌面屏幕像素坐标 → 原始截图像素坐标（要求 client_origin 已提供）。"""
        if not isinstance(point, PixelPoint):
            raise ValueError("screen_to_image 需要 PixelPoint")
        origin: PixelPoint = self._require_client_origin()
        image_x: int = point.x - origin.x + self.content_rect.x
        image_y: int = point.y - origin.y + self.content_rect.y
        return _pixel_point_or_raise(image_x, image_y, "screen_to_image")

    def design_to_screen(self, point: DesignPoint) -> PixelPoint:
        """设计坐标 → 桌面屏幕像素坐标（要求 client_origin 已提供）。"""
        self._require_client_origin()
        return self.image_to_screen(self.design_to_image(point))

    def screen_to_design(self, point: PixelPoint) -> DesignPoint:
        """桌面屏幕像素坐标 → 设计坐标（要求 client_origin 已提供）。"""
        self._require_client_origin()
        return self.image_to_design(self.screen_to_image(point))


@dataclass(frozen=True, slots=True)
class Frame:
    """一帧归一化画面及其变换、画质与时间信息。

    ``image`` 必须为 RGB、1920×1080；PIL 对象不参与 repr/eq，方便测试与日志。
    ``captured_at`` 必须是带时区的 datetime，构造时统一换算为 UTC。
    """

    frame_id: int
    batch_id: int
    captured_at: datetime
    image: Image.Image = field(repr=False, compare=False)
    transform: FrameTransform
    quality: FrameQuality

    def __post_init__(self) -> None:
        for name, value in (("frame_id", self.frame_id), ("batch_id", self.batch_id)):
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(f"Frame.{name} 必须是 int：{value!r}")
            if value < 0:
                raise ValueError(f"Frame.{name} 不能为负：{value}")
        if not isinstance(self.captured_at, datetime):
            raise ValueError("Frame.captured_at 必须是 datetime")
        if (
            self.captured_at.tzinfo is None
            or self.captured_at.utcoffset() is None
        ):
            raise ValueError("Frame.captured_at 必须是 timezone-aware datetime")
        object.__setattr__(
            self, "captured_at", self.captured_at.astimezone(timezone.utc)
        )
        if not isinstance(self.image, Image.Image):
            raise ValueError("Frame.image 必须是 PIL.Image.Image")
        if self.image.mode != "RGB":
            raise ValueError(f"Frame.image 必须为 RGB 模式：{self.image.mode!r}")
        if self.image.size != (DESIGN_WIDTH, DESIGN_HEIGHT):
            raise ValueError(
                f"Frame.image 必须为 {DESIGN_WIDTH}×{DESIGN_HEIGHT}：{self.image.size!r}"
            )
        if not isinstance(self.transform, FrameTransform):
            raise ValueError("Frame.transform 必须是 FrameTransform")
        if not isinstance(self.quality, FrameQuality):
            raise ValueError("Frame.quality 必须是 FrameQuality")

    @property
    def is_trustworthy(self) -> bool:
        return self.quality.is_trustworthy


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def normalize_frame(
    image: Image.Image,
    content_rect: PixelRect,
    *,
    client_origin: PixelPoint | None = None,
    frame_id: int = 0,
    batch_id: int = 0,
    captured_at: datetime | None = None,
    quality: FrameQuality | None = None,
) -> Frame:
    """把原始截图按客户区 cover 归一化为 RGB 1920×1080 的 :class:`Frame`。

    - ``image``：原始截图（可含标题栏/边框，也可以是已裁好的客户区）；
    - ``content_rect``：客户区在 ``image`` 中的位置；
    - ``client_origin``：客户区左上角在桌面屏幕的坐标（仅屏幕换算需要）；
    - 默认质量全为 True、来源为 ``UNKNOWN``；默认时间为当前 UTC 时间。
    """
    if not isinstance(image, Image.Image):
        raise ValueError("normalize_frame 的 image 必须是 PIL.Image.Image")
    if not isinstance(content_rect, PixelRect):
        raise ValueError("normalize_frame 的 content_rect 必须是 PixelRect")
    source_size: PixelSize = PixelSize(image.width, image.height)
    if (
        content_rect.right > source_size.width
        or content_rect.bottom > source_size.height
    ):
        raise ValueError(
            f"content_rect {content_rect!r} 超出源图 "
            f"{source_size.width}×{source_size.height}"
        )

    transform: FrameTransform = FrameTransform.for_content(
        source_size, content_rect, client_origin=client_origin
    )
    rgb_image: Image.Image = image if image.mode == "RGB" else image.convert("RGB")
    view: PixelRect = transform.view_rect
    cropped: Image.Image = rgb_image.crop((view.x, view.y, view.right, view.bottom))
    # 16:9 且目标尺寸一致时保持恒等，不引入任何重采样。
    normalized: Image.Image = (
        cropped
        if cropped.size == (DESIGN_WIDTH, DESIGN_HEIGHT)
        else cropped.resize(
            (DESIGN_WIDTH, DESIGN_HEIGHT), Image.Resampling.LANCZOS
        )
    )

    effective_quality: FrameQuality = (
        quality if quality is not None else FrameQuality()
    )
    effective_captured_at: datetime = (
        captured_at if captured_at is not None else _utc_now()
    )
    return Frame(
        frame_id=frame_id,
        batch_id=batch_id,
        captured_at=effective_captured_at,
        image=normalized,
        transform=transform,
        quality=effective_quality,
    )


def load_frame_file(
    path: Path,
    content_rect: PixelRect,
    *,
    client_origin: PixelPoint | None = None,
    frame_id: int = 0,
    batch_id: int = 0,
    captured_at: datetime | None = None,
    quality: FrameQuality | None = None,
) -> Frame:
    """从离线截图文件加载一帧（供回放/回归使用；不硬编码任何夹具路径）。

    默认 ``quality.source`` 为 ``FrameSource.FILE``。``path`` 建议传 ``Path``；
    运行时也接受 ``str``，入口会统一转成 ``Path``。
    """
    source_path: Path = Path(path)
    with Image.open(source_path) as source_image:
        source_image.load()
        rgb_image: Image.Image = source_image.convert("RGB")
    effective_quality: FrameQuality = (
        quality
        if quality is not None
        else FrameQuality(source=FrameSource.FILE)
    )
    return normalize_frame(
        rgb_image,
        content_rect,
        client_origin=client_origin,
        frame_id=frame_id,
        batch_id=batch_id,
        captured_at=captured_at,
        quality=effective_quality,
    )
