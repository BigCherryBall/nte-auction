"""只读抓屏：把 1920×1080 客户区截图构造为 :class:`Frame`。

安全边界：
- ``capture_client`` 默认要求窗口在前台且未最小化；窗口不在前台、已最小化或
  客户区不是恰好 1920×1080 时**在抓屏之前**返回 ``CaptureOutcome(ok=False, ...)``，
  绝不拿可能被其它窗口遮挡的桌面画面冒充游戏画面。
- 只用 ``PIL.ImageGrab.grab(bbox=客户区, all_screens=True)`` 读取像素；
  本模块不导入、不调用任何键鼠输入接口，也不激活窗口。
- 抓屏结果必须恰好是 1920×1080 客户区；不做 resize、裁剪或坐标映射。抓屏/
  构造帧抛出的异常一律转成 ``CaptureOutcome`` 的失败结果，不向调用方冒泡。
- 可注入 :class:`ScreenSource`（或 ``PillowScreenSource(grab=假函数)``）做离线单测。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Protocol

from PIL import Image, ImageGrab

from .frame import (
    FRAME_HEIGHT,
    FRAME_WIDTH,
    Frame,
    FrameQuality,
    FrameSource,
    PixelRect,
    frame_from_image,
)
from .window import (
    GAME_PROCESS_NAME,
    GAME_TITLE_KEYWORD,
    IS_WINDOWS,
    LocatedWindow,
    ensure_dpi_awareness,
    find_game_window,
    recheck_located_window,
)


class GrabFunction(Protocol):
    """``PIL.ImageGrab.grab`` 的最小协议，方便测试注入假抓屏函数。"""

    def __call__(
        self,
        *,
        bbox: tuple[int, int, int, int],
        all_screens: bool,
    ) -> Image.Image: ...


class ScreenSource(Protocol):
    """只读屏幕来源：返回窗口客户区的原始截图（尺寸应等于 1920×1080 的 client_rect）。"""

    def capture(self, window: LocatedWindow) -> Image.Image: ...


class CurrentWindowCheck(Enum):
    """实时抓屏前后是否按句柄重查窗口状态。"""

    AUTO = "auto"  # 仅默认实时抓屏（source=None 且 Windows）启用
    ALWAYS = "always"
    NEVER = "never"


@dataclass(frozen=True, slots=True)
class PillowScreenSource:
    """默认来源：Pillow ``ImageGrab.grab`` 只抓窗口客户区，不抓整个桌面。"""

    grab: GrabFunction = ImageGrab.grab

    def capture(self, window: LocatedWindow) -> Image.Image:
        if not isinstance(window, LocatedWindow):
            raise ValueError("PillowScreenSource.capture 需要 LocatedWindow")
        if sys.platform == "win32":
            # 幂等；确保 bbox 与 Win32 定位结果使用同一套物理像素坐标。
            ensure_dpi_awareness()
        rect: PixelRect = window.client_rect
        bbox: tuple[int, int, int, int] = (
            rect.x,
            rect.y,
            rect.right,
            rect.bottom,
        )
        image: Image.Image = self.grab(bbox=bbox, all_screens=True)
        return image


@dataclass(frozen=True, slots=True)
class CaptureOutcome:
    """一次抓屏尝试的结果对象。

    - 成功：``ok=True``、``frame`` 非空、``error=None``；
    - 失败：``ok=False``、``frame=None``、``error`` 为非空说明；
    - ``window`` 是本次尝试的窗口快照（没有窗口时可为 None）。
    """

    ok: bool
    frame: Frame | None = None
    error: str | None = None
    window: LocatedWindow | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.ok, bool):
            raise ValueError(f"CaptureOutcome.ok 必须是 bool：{self.ok!r}")
        if self.frame is not None and not isinstance(self.frame, Frame):
            raise ValueError("CaptureOutcome.frame 必须是 Frame 或 None")
        if self.error is not None and (
            not isinstance(self.error, str) or not self.error.strip()
        ):
            raise ValueError("CaptureOutcome.error 必须是非空 str 或 None")
        if self.window is not None and not isinstance(self.window, LocatedWindow):
            raise ValueError("CaptureOutcome.window 必须是 LocatedWindow 或 None")
        if self.ok:
            if self.frame is None:
                raise ValueError("CaptureOutcome.ok=True 时必须提供 frame")
            if self.error is not None:
                raise ValueError("CaptureOutcome.ok=True 时 error 必须为 None")
        else:
            if self.frame is not None:
                raise ValueError("CaptureOutcome.ok=False 时 frame 必须为 None")
            if self.error is None:
                raise ValueError("CaptureOutcome.ok=False 时必须提供明确的 error")

    @classmethod
    def success(
        cls,
        frame: Frame,
        *,
        window: LocatedWindow | None = None,
    ) -> CaptureOutcome:
        return cls(ok=True, frame=frame, error=None, window=window)

    @classmethod
    def failure(
        cls,
        error: str,
        *,
        window: LocatedWindow | None = None,
    ) -> CaptureOutcome:
        return cls(ok=False, frame=None, error=error, window=window)


def _validate_frame_arguments(
    frame_id: int,
    batch_id: int,
    now: datetime | None,
) -> None:
    for name, value in (("frame_id", frame_id), ("batch_id", batch_id)):
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"capture_client.{name} 必须是非负 int：{value!r}")
    if now is not None:
        if not isinstance(now, datetime):
            raise ValueError("capture_client.now 必须是 datetime 或 None")
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("capture_client.now 必须是 timezone-aware datetime")


def capture_client(
    window: LocatedWindow,
    *,
    frame_id: int = 0,
    batch_id: int = 0,
    now: datetime | None = None,
    require_foreground: bool = True,
    source: ScreenSource | None = None,
    quality: FrameQuality | None = None,
    validate_current: CurrentWindowCheck = CurrentWindowCheck.AUTO,
) -> CaptureOutcome:
    """只读抓取 ``window`` 的 1920×1080 客户区并构造一帧。

    - 只读：不激活窗口、不发送任何点击/按键；
    - ``require_foreground=True``（默认）时，前台 / 未最小化 / 客户区必须恰好
      1920×1080 的检查不通过便**不调用抓屏源**，直接返回失败结果；
    - ``require_foreground=False`` 允许后台抓取（仍拒绝最小化窗口、非法尺寸与
      非 1920×1080 客户区），
      此时默认 ``quality.foreground`` 如实取 ``window.foreground``；
    - ``validate_current`` 为 ``AUTO`` 时，仅在走默认实时抓屏（``source=None``
      且 Windows）时启用：抓屏前后都按句柄重新核对前台/最小化/客户区几何，防
      窗口在定位与抓屏之间被切走；注入假 source 的离线单测默认跳过。显式传
      ``ALWAYS`` 做 recheck（测试可配 mock）；回放/假句柄时可传 ``NEVER``；
    - 抓屏源返回的图像必须恰好是 1920×1080 客户区尺寸（与 ``client_rect`` 一致）；
      尺寸不符直接失败，绝不 resize 或裁剪。随后经 :func:`frame_from_image`
      校验后直接构造 ``Frame``（非 RGB 仅做 ``convert("RGB")``，像素不变）。
    - 默认 ``quality`` 为 ``window_ok=True, foreground=window.foreground,
      stable=False, source=SCREEN``：单次抓屏成功不等于画面稳定；必须由调用方用
      重复抓屏/同页确认后再把 ``stable`` 置 True（``observe_live`` 已实现两次抓屏）。
      也可显式传 ``quality=`` 提供由调用方验证过的质量标记。
    - ``frame_id`` / ``batch_id`` / ``now`` 属于调用参数：非法时直接抛
      ``ValueError``；抓屏与构造帧阶段的异常转成失败 ``CaptureOutcome``。
    """
    if not isinstance(window, LocatedWindow):
        raise ValueError("capture_client 的 window 必须是 LocatedWindow")
    if not isinstance(require_foreground, bool):
        raise ValueError("capture_client.require_foreground 必须是 bool")
    if not isinstance(validate_current, CurrentWindowCheck):
        raise ValueError("capture_client.validate_current 必须是 CurrentWindowCheck")
    if quality is not None and not isinstance(quality, FrameQuality):
        raise ValueError("capture_client.quality 必须是 FrameQuality 或 None")
    _validate_frame_arguments(frame_id, batch_id, now)

    client: PixelRect = window.client_rect
    if window.minimized:
        return CaptureOutcome.failure("窗口已最小化，拒绝抓屏", window=window)
    # 防御式检查：PixelRect 本身已保证宽高为正，这里仍显式拒绝，避免脏数据进入抓屏。
    if client.width <= 0 or client.height <= 0:
        return CaptureOutcome.failure(
            f"客户区宽高无效：{client.width}×{client.height}，拒绝抓屏",
            window=window,
        )
    if client.width != FRAME_WIDTH or client.height != FRAME_HEIGHT:
        return CaptureOutcome.failure(
            f"游戏客户区必须恰好为 {FRAME_WIDTH}×{FRAME_HEIGHT}，实际 "
            f"{client.width}×{client.height}；本程序不支持其他分辨率，拒绝抓屏",
            window=window,
        )
    if require_foreground and not window.foreground:
        return CaptureOutcome.failure(
            "窗口不在前台，拒绝抓屏（避免把被遮挡的屏幕当作游戏画面）",
            window=window,
        )

    should_validate: bool = (
        validate_current is CurrentWindowCheck.ALWAYS
        or (
            validate_current is CurrentWindowCheck.AUTO
            and source is None
            and IS_WINDOWS
        )
    )
    if should_validate:
        before_error: str = _current_window_error(
            window, client, require_foreground=require_foreground
        )
        if before_error:
            return CaptureOutcome.failure(before_error, window=window)

    resolved_source: ScreenSource = (
        source if source is not None else PillowScreenSource()
    )
    captured_foreground: bool = window.foreground
    try:
        raw_image: Image.Image = resolved_source.capture(window)
        if should_validate:
            after_error: str = _current_window_error(
                window, client, require_foreground=require_foreground
            )
            if after_error:
                return CaptureOutcome.failure(
                    f"抓屏期间窗口状态变化，丢弃该帧：{after_error}",
                    window=window,
                )
            if not require_foreground:
                # require_foreground=False 时 _current_window_error 不比较前台；
                # 质量位必须反映抓屏后的真实前台状态，而不是旧快照。
                try:
                    current_state: LocatedWindow | None = recheck_located_window(window)
                except Exception as exc:
                    return CaptureOutcome.failure(
                        f"抓屏后无法重新确认窗口状态：{type(exc).__name__}: {exc}",
                        window=window,
                    )
                if current_state is None:
                    return CaptureOutcome.failure(
                        "抓屏期间窗口已关闭或不再匹配异环游戏窗口",
                        window=window,
                    )
                captured_foreground = current_state.foreground
        if not isinstance(raw_image, Image.Image):
            return CaptureOutcome.failure(
                f"抓屏结果不是 PIL.Image：{type(raw_image).__name__}",
                window=window,
            )
        if raw_image.width != client.width or raw_image.height != client.height:
            return CaptureOutcome.failure(
                f"抓屏尺寸 {raw_image.width}×{raw_image.height} 与客户区 "
                f"{client.width}×{client.height} 不一致（要求 "
                f"{FRAME_WIDTH}×{FRAME_HEIGHT}），拒绝抓屏",
                window=window,
            )
        effective_quality: FrameQuality = (
            quality
            if quality is not None
            else FrameQuality(
                window_ok=True,
                foreground=captured_foreground,
                # 单次抓屏不证明页面稳定；真实 EyePort 必须重复确认。
                stable=False,
                source=FrameSource.SCREEN,
            )
        )
        frame: Frame = frame_from_image(
            raw_image,
            frame_id=frame_id,
            batch_id=batch_id,
            captured_at=now,
            quality=effective_quality,
        )
    except Exception as exc:
        return CaptureOutcome.failure(f"抓屏/构造帧失败：{exc}", window=window)
    return CaptureOutcome.success(frame, window=window)


def _current_window_error(
    window: LocatedWindow,
    expected_client: PixelRect,
    *,
    require_foreground: bool,
) -> str | None:
    """按句柄重查当前窗口；返回错误说明，None 表示仍满足抓屏条件。"""
    try:
        current: LocatedWindow | None = recheck_located_window(window)
    except Exception as exc:
        return f"无法重新确认窗口状态：{type(exc).__name__}: {exc}"
    if current is None:
        return "窗口已关闭或不再匹配异环游戏窗口"
    if current.minimized:
        return "窗口已最小化"
    if current.client_rect != expected_client:
        return (
            f"客户区已变化：期望 {expected_client.width}×{expected_client.height}，"
            f"实际 {current.client_rect.width}×{current.client_rect.height}"
        )
    if require_foreground and not current.foreground:
        return "窗口已不在前台"
    return None


def find_and_capture_game(
    *,
    frame_id: int = 0,
    batch_id: int = 0,
    now: datetime | None = None,
    require_foreground: bool = True,
    source: ScreenSource | None = None,
    quality: FrameQuality | None = None,
    validate_current: CurrentWindowCheck = CurrentWindowCheck.AUTO,
) -> CaptureOutcome:
    """定位异环窗口并抓取一帧；未找到窗口时返回带明确 error 的失败结果。"""
    window: LocatedWindow | None = find_game_window()
    if window is None:
        return CaptureOutcome.failure(
            f"未找到异环游戏窗口（标题含“{GAME_TITLE_KEYWORD}”或进程 {GAME_PROCESS_NAME}）"
        )
    return capture_client(
        window,
        frame_id=frame_id,
        batch_id=batch_id,
        now=now,
        require_foreground=require_foreground,
        source=source,
        quality=quality,
        validate_current=validate_current,
    )
