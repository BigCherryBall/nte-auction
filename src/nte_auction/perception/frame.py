"""帧、画质与固定 1920×1080 客户区校验。

本模块只做纯数据处理，不接触窗口、不抓屏、不发送输入：

- 程序只支持游戏客户区 1920×1080；一帧的 ``image`` 必为恰好该尺寸的 RGB 图像。
- 本模块不做 cover 裁剪、缩放、resize 或设计坐标映射，也不猜测窗口位置。
  调用方必须先把截图裁成完整的 1920×1080 客户区；任何其他尺寸都显式抛出
  ``ValueError``，绝不静默缩放。
- 像素几何类型（``PixelPoint`` / ``PixelSize`` / ``PixelRect``）仍供窗口定位
  与抓屏模块描述屏幕/客户区矩形，不参与帧缩放。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum

from PIL import Image

FRAME_WIDTH: int = 1920
FRAME_HEIGHT: int = 1080
FRAME_SIZE: tuple[int, int] = (FRAME_WIDTH, FRAME_HEIGHT)


def _require_int(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{name} 必须是 int：{value!r}")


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


@dataclass(frozen=True, slots=True)
class Frame:
    """一帧 1920×1080 RGB 客户区画面及其画质与时间信息。

    ``image`` 必须为 RGB、恰好 1920×1080；PIL 对象不参与 repr/eq，方便测试与
    日志。``captured_at`` 必须是带时区的 datetime，构造时统一换算为 UTC。
    本类型不做缩放或裁剪：尺寸/模式不符直接抛 ``ValueError``。
    """

    frame_id: int
    batch_id: int
    captured_at: datetime
    image: Image.Image = field(repr=False, compare=False)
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
        if self.image.size != FRAME_SIZE:
            raise ValueError(
                f"Frame.image 必须恰好为 {FRAME_WIDTH}×{FRAME_HEIGHT}："
                f"{self.image.size!r}"
            )
        if not isinstance(self.quality, FrameQuality):
            raise ValueError("Frame.quality 必须是 FrameQuality")

    @property
    def is_trustworthy(self) -> bool:
        return self.quality.is_trustworthy


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def frame_from_image(
    image: Image.Image,
    *,
    frame_id: int = 0,
    batch_id: int = 0,
    captured_at: datetime | None = None,
    quality: FrameQuality | None = None,
) -> Frame:
    """用一张 1920×1080 客户区图像构造 :class:`Frame`。

    - ``image`` 必须是 PIL 图像且尺寸恰好为 1920×1080；不裁剪、不缩放、
      不 resize，尺寸不符直接抛 ``ValueError``；
    - 非 RGB 图像（如 RGBA/灰度/调色板）会 ``convert("RGB")``，像素位置不变；
    - 默认质量全为 True、来源为 ``UNKNOWN``；默认时间为当前 UTC 时间。
    """
    if not isinstance(image, Image.Image):
        raise ValueError("frame_from_image 的 image 必须是 PIL.Image.Image")
    if image.size != FRAME_SIZE:
        raise ValueError(
            f"客户区图像必须恰好为 {FRAME_WIDTH}×{FRAME_HEIGHT}，实际 "
            f"{image.width}×{image.height}；本程序不做缩放/裁剪，"
            "请先把截图裁成完整 1920×1080 客户区"
        )
    if image.mode == "RGB":
        rgb_image: Image.Image = image
    else:
        try:
            rgb_image = image.convert("RGB")
        except Exception as exc:  # noqa: BLE001 - 明确转成对调用方一致的 ValueError
            raise ValueError(
                f"图像无法转换为 RGB：{type(exc).__name__}: {exc}"
            ) from exc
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
        image=rgb_image,
        quality=effective_quality,
    )
