"""P3 感知层基础测试：Frame / 坐标归一化 / Windows 窗口定位 / 只读抓屏。

所有抓屏测试都注入假来源或假 grab 函数，不读取真实桌面；Windows 窗口定位测试
只调用只读 Win32 API，找不到游戏窗口时 skip，绝不激活窗口或发送输入。
"""

from __future__ import annotations

import unittest
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from PIL import Image

from nte_auction.perception import window as window_module
from nte_auction.perception.capture import (
    CaptureOutcome,
    PillowScreenSource,
    ScreenSource,
    capture_client,
    find_and_capture_game,
)
from nte_auction.perception.frame import (
    DESIGN_HEIGHT,
    DESIGN_WIDTH,
    DesignPoint,
    Frame,
    FrameCoordinateError,
    FrameQuality,
    FrameSource,
    FrameTransform,
    PixelPoint,
    PixelRect,
    PixelSize,
    cover_view_rect,
    load_frame_file,
    normalize_frame,
)
from nte_auction.perception.window import (
    GAME_PROCESS_NAME,
    GAME_TITLE_KEYWORD,
    LocatedWindow,
    PerceptionPlatformError,
    ensure_dpi_awareness,
    find_game_window,
    find_game_windows,
)

REPO_ROOT: Path = Path(__file__).resolve().parents[1]
NEW_SHOT_PATH: Path = REPO_ROOT / "tests" / "fixtures" / "new_shot" / "拍卖主界面.png"
OLD_SHOT_PATH: Path = (
    REPO_ROOT
    / "tests"
    / "fixtures"
    / "screenshots"
    / "真实全屏截图"
    / "对局1-第一回合开始.png"
)


@dataclass(frozen=True, slots=True)
class _TransformCase:
    label: str
    source_size: PixelSize
    content_rect: PixelRect
    expected_view: PixelRect
    expected_scale: float
    client_origin: PixelPoint


_TRANSFORM_CASES: tuple[_TransformCase, ...] = (
    _TransformCase(
        "1920x1080-identity",
        PixelSize(1920, 1080),
        PixelRect(0, 0, 1920, 1080),
        PixelRect(0, 0, 1920, 1080),
        1.0,
        PixelPoint(100, 50),
    ),
    _TransformCase(
        "1922x1112-bordered-client",
        PixelSize(1922, 1112),
        PixelRect(1, 31, 1920, 1080),
        PixelRect(1, 31, 1920, 1080),
        1.0,
        PixelPoint(349, 53),
    ),
    _TransformCase(
        "2560x1440-downscale",
        PixelSize(2560, 1440),
        PixelRect(0, 0, 2560, 1440),
        PixelRect(0, 0, 2560, 1440),
        2560 / 1920,
        PixelPoint(100, 80),
    ),
    _TransformCase(
        "16:10-1920x1200",
        PixelSize(1920, 1200),
        PixelRect(0, 0, 1920, 1200),
        PixelRect(0, 60, 1920, 1080),
        1.0,
        PixelPoint(20, 40),
    ),
    _TransformCase(
        "16:10-2560x1600",
        PixelSize(2560, 1600),
        PixelRect(0, 0, 2560, 1600),
        PixelRect(0, 80, 2560, 1440),
        2560 / 1920,
        PixelPoint(30, 20),
    ),
    _TransformCase(
        "ultrawide-3440x1440",
        PixelSize(3440, 1440),
        PixelRect(0, 0, 3440, 1440),
        PixelRect(440, 0, 2560, 1440),
        2560 / 1920,
        PixelPoint(60, 10),
    ),
    _TransformCase(
        "ultrawide-2560x1080",
        PixelSize(2560, 1080),
        PixelRect(0, 0, 2560, 1080),
        PixelRect(320, 0, 1920, 1080),
        1.0,
        PixelPoint(12, 24),
    ),
    _TransformCase(
        "small-1280x720-upscale",
        PixelSize(1280, 720),
        PixelRect(0, 0, 1280, 720),
        PixelRect(0, 0, 1280, 720),
        1280 / 1920,
        PixelPoint(200, 150),
    ),
    _TransformCase(
        "4:3-1440x1080",
        PixelSize(1440, 1080),
        PixelRect(0, 0, 1440, 1080),
        PixelRect(0, 135, 1440, 810),
        0.75,
        PixelPoint(50, 60),
    ),
    _TransformCase(
        "16:9-1600x900",
        PixelSize(1600, 900),
        PixelRect(0, 0, 1600, 900),
        PixelRect(0, 0, 1600, 900),
        1600 / 1920,
        PixelPoint(25, 35),
    ),
    _TransformCase(
        "4k-3840x2160",
        PixelSize(3840, 2160),
        PixelRect(0, 0, 3840, 2160),
        PixelRect(0, 0, 3840, 2160),
        2.0,
        PixelPoint(10, 10),
    ),
    _TransformCase(
        "odd-1366x768-integer-crop",
        PixelSize(1366, 768),
        PixelRect(0, 0, 1366, 768),
        PixelRect(0, 0, 1365, 768),
        768 / 1080,
        PixelPoint(10, 20),
    ),
)


def _image_roundtrip_points(rect: PixelRect) -> tuple[PixelPoint, ...]:
    center_x: int = rect.x + rect.width // 2
    center_y: int = rect.y + rect.height // 2
    return (
        PixelPoint(rect.x, rect.y),
        PixelPoint(rect.right - 1, rect.y),
        PixelPoint(rect.x, rect.bottom - 1),
        PixelPoint(rect.right - 1, rect.bottom - 1),
        PixelPoint(center_x, center_y),
        PixelPoint(rect.x, center_y),
    )


def _design_roundtrip_points() -> tuple[DesignPoint, ...]:
    return (
        DesignPoint(0.0, 0.0),
        DesignPoint(0.5, 0.5),
        DesignPoint(959.75, 539.25),
        DesignPoint(1919.5, 1079.5),
        DesignPoint(1920.0, 1080.0),
    )


def _make_frame(*, foreground: bool = True) -> Frame:
    return normalize_frame(
        Image.new("RGB", (DESIGN_WIDTH, DESIGN_HEIGHT), (3, 4, 5)),
        PixelRect(0, 0, DESIGN_WIDTH, DESIGN_HEIGHT),
        client_origin=PixelPoint(349, 53),
        quality=FrameQuality(foreground=foreground, source=FrameSource.SCREEN),
    )


def _sample_window(
    *,
    foreground: bool = True,
    minimized: bool = False,
    client_rect: PixelRect | None = None,
) -> LocatedWindow:
    rect: PixelRect = (
        client_rect if client_rect is not None else PixelRect(349, 53, 1920, 1080)
    )
    return LocatedWindow(
        handle=424242,
        title="异环  ",
        process_id=13452,
        process_name="HTGame.exe",
        window_rect=PixelRect(
            max(0, rect.x - 8),
            max(0, rect.y - 31),
            rect.width + 16,
            rect.height + 39,
        ),
        client_rect=rect,
        foreground=foreground,
        minimized=minimized,
    )


class _RecordingSource:
    """测试用 ScreenSource：记录调用并返回固定图像，不访问桌面。"""

    image: Image.Image
    calls: list[LocatedWindow]

    def __init__(self, image: Image.Image) -> None:
        self.image = image
        self.calls = []

    def capture(self, window: LocatedWindow) -> Image.Image:
        self.calls.append(window)
        return self.image


def _expect_frame(outcome: CaptureOutcome) -> Frame:
    frame: Frame | None = outcome.frame
    if frame is None:
        raise AssertionError(f"CaptureOutcome 成功时必须有 frame：{outcome.error!r}")
    return frame


class PixelGeometryTest(unittest.TestCase):
    def test_valid_geometry_values(self) -> None:
        point: PixelPoint = PixelPoint(0, 0)
        self.assertEqual((point.x, point.y), (0, 0))
        rect: PixelRect = PixelRect(10, 20, 30, 40)
        self.assertEqual((rect.right, rect.bottom), (40, 60))
        self.assertEqual(rect.size, PixelSize(30, 40))
        self.assertEqual((rect.center_x, rect.center_y), (25.0, 40.0))
        self.assertTrue(rect.contains_rect(PixelRect(10, 20, 30, 40)))
        self.assertFalse(rect.contains_rect(PixelRect(9, 20, 30, 40)))
        design: DesignPoint = DesignPoint(1, 2)
        self.assertEqual(design.x, 1.0)
        self.assertIsInstance(design.x, float)

    def test_negative_pixel_values_are_rejected(self) -> None:
        with self.assertRaises(ValueError):
            PixelPoint(-1, 0)
        with self.assertRaises(ValueError):
            PixelPoint(0, -1)
        with self.assertRaises(ValueError):
            PixelPoint(True, 0)
        with self.assertRaises(ValueError):
            PixelRect(-1, 0, 10, 10)
        with self.assertRaises(ValueError):
            PixelRect(0, -1, 10, 10)
        with self.assertRaises(ValueError):
            PixelSize(0, 10)
        with self.assertRaises(ValueError):
            PixelSize(10, 0)
        with self.assertRaises(ValueError):
            PixelSize(-1, 10)

    def test_rect_requires_positive_size(self) -> None:
        with self.assertRaises(ValueError):
            PixelRect(0, 0, 0, 10)
        with self.assertRaises(ValueError):
            PixelRect(0, 0, 10, 0)
        with self.assertRaises(ValueError):
            PixelRect(0, 0, -1, 10)

    def test_design_point_requires_finite_numbers(self) -> None:
        with self.assertRaises(ValueError):
            DesignPoint(float("nan"), 0.0)
        with self.assertRaises(ValueError):
            DesignPoint(0.0, float("inf"))
        with self.assertRaises(ValueError):
            DesignPoint(True, 0.0)


class FrameTransformTest(unittest.TestCase):
    def test_cover_view_and_scale(self) -> None:
        for case in _TRANSFORM_CASES:
            with self.subTest(case=case.label):
                transform: FrameTransform = FrameTransform.for_content(
                    case.source_size,
                    case.content_rect,
                    client_origin=case.client_origin,
                )
                self.assertEqual(transform.source_size, case.source_size)
                self.assertEqual(transform.content_rect, case.content_rect)
                self.assertEqual(transform.view_rect, case.expected_view)
                self.assertEqual(
                    cover_view_rect(case.content_rect), case.expected_view
                )
                self.assertAlmostEqual(transform.scale, case.expected_scale, places=9)
                self.assertEqual(transform.client_origin, case.client_origin)
                self.assertTrue(
                    case.content_rect.contains_rect(transform.view_rect),
                    f"view {transform.view_rect} 必须位于 content {case.content_rect} 内",
                )
                source_rect: PixelRect = PixelRect(
                    0, 0, case.source_size.width, case.source_size.height
                )
                self.assertTrue(source_rect.contains_rect(case.content_rect))
                self.assertLessEqual(
                    abs(transform.view_rect.center_x - case.content_rect.center_x),
                    0.5,
                )
                self.assertLessEqual(
                    abs(transform.view_rect.center_y - case.content_rect.center_y),
                    0.5,
                )

    def test_16_9_sizes_have_identity_crop(self) -> None:
        for width, height in ((1920, 1080), (2560, 1440), (1280, 720), (3840, 2160)):
            with self.subTest(size=(width, height)):
                content: PixelRect = PixelRect(0, 0, width, height)
                transform: FrameTransform = FrameTransform.for_content(
                    PixelSize(width, height), content
                )
                self.assertEqual(transform.view_rect, content)
                self.assertAlmostEqual(transform.scale, width / DESIGN_WIDTH, places=9)

    def test_16_10_and_ultrawide_crop_centered(self) -> None:
        tall: FrameTransform = FrameTransform.for_content(
            PixelSize(1920, 1200), PixelRect(0, 0, 1920, 1200)
        )
        self.assertEqual(tall.view_rect, PixelRect(0, 60, 1920, 1080))
        self.assertAlmostEqual(tall.scale, 1.0, places=9)
        wide: FrameTransform = FrameTransform.for_content(
            PixelSize(3440, 1440), PixelRect(0, 0, 3440, 1440)
        )
        self.assertEqual(wide.view_rect, PixelRect(440, 0, 2560, 1440))
        self.assertAlmostEqual(wide.scale, 2560 / 1920, places=9)

    def test_image_design_round_trips(self) -> None:
        for case in _TRANSFORM_CASES:
            with self.subTest(case=case.label):
                transform: FrameTransform = FrameTransform.for_content(
                    case.source_size, case.content_rect
                )
                for point in _image_roundtrip_points(
                    case.content_rect
                ) + _image_roundtrip_points(case.expected_view):
                    design: DesignPoint = transform.image_to_design(point)
                    restored: PixelPoint = transform.design_to_image(design)
                    self.assertEqual(
                        restored,
                        point,
                        f"image→design→image 应无损：{point} -> {design} -> {restored}",
                    )
                    self.assertLessEqual(
                        abs(restored.x - point.x), 0.5 + 1e-9
                    )
                    self.assertLessEqual(
                        abs(restored.y - point.y), 0.5 + 1e-9
                    )
                for design in _design_roundtrip_points():
                    image_point: PixelPoint = transform.design_to_image(design)
                    expected_x: float = (
                        transform.view_rect.x + design.x * transform.scale
                    )
                    expected_y: float = (
                        transform.view_rect.y + design.y * transform.scale
                    )
                    # 设计→|image| 的取整误差不超过 0.5 截图/屏幕像素（< 0.51）。
                    self.assertLessEqual(
                        abs(image_point.x - expected_x), 0.5 + 1e-9
                    )
                    self.assertLessEqual(
                        abs(image_point.y - expected_y), 0.5 + 1e-9
                    )
                    back: DesignPoint = transform.image_to_design(image_point)
                    again: PixelPoint = transform.design_to_image(back)
                    self.assertEqual(again, image_point)
                    self.assertLessEqual(
                        abs(back.x - design.x),
                        0.5 / transform.scale + 1e-6,
                    )
                    self.assertLessEqual(
                        abs(back.y - design.y),
                        0.5 / transform.scale + 1e-6,
                    )

    def test_screen_round_trips(self) -> None:
        for case in _TRANSFORM_CASES:
            with self.subTest(case=case.label):
                transform: FrameTransform = FrameTransform.for_content(
                    case.source_size,
                    case.content_rect,
                    client_origin=case.client_origin,
                )
                content: PixelRect = case.content_rect
                origin: PixelPoint = case.client_origin
                # 客户区左上角在截图里是 content 原点，在屏幕上是 client_origin。
                self.assertEqual(
                    transform.image_to_screen(PixelPoint(content.x, content.y)),
                    origin,
                )
                self.assertEqual(
                    transform.screen_to_image(origin),
                    PixelPoint(content.x, content.y),
                )
                self.assertEqual(
                    transform.design_to_screen(DesignPoint(0.0, 0.0)),
                    transform.image_to_screen(
                        PixelPoint(
                            transform.view_rect.x, transform.view_rect.y
                        )
                    ),
                )

                for image_point in _image_roundtrip_points(
                    content
                ) + _image_roundtrip_points(case.expected_view):
                    screen_point: PixelPoint = transform.image_to_screen(image_point)
                    self.assertEqual(
                        transform.screen_to_image(screen_point), image_point
                    )
                    design: DesignPoint = transform.screen_to_design(screen_point)
                    self.assertEqual(
                        transform.design_to_screen(design), screen_point
                    )
                    self.assertLessEqual(
                        abs(
                            design.x
                            - (
                                image_point.x - transform.view_rect.x
                            )
                            / transform.scale
                        ),
                        0.5 / transform.scale + 1e-6,
                    )

                for design in _design_roundtrip_points():
                    screen_point: PixelPoint = transform.design_to_screen(design)
                    back: DesignPoint = transform.screen_to_design(screen_point)
                    self.assertLessEqual(
                        abs(back.x - design.x),
                        0.5 / transform.scale + 1e-6,
                    )
                    self.assertLessEqual(
                        abs(back.y - design.y),
                        0.5 / transform.scale + 1e-6,
                    )
                    self.assertEqual(
                        transform.design_to_screen(back), screen_point
                    )

    def test_missing_client_origin_raises_clear_error(self) -> None:
        self.assertTrue(issubclass(FrameCoordinateError, ValueError))
        transform: FrameTransform = FrameTransform.for_content(
            PixelSize(1922, 1112), PixelRect(1, 31, 1920, 1080)
        )
        self.assertIsNone(transform.client_origin)
        with self.assertRaisesRegex(FrameCoordinateError, "client_origin"):
            transform.design_to_screen(DesignPoint(960.0, 540.0))
        with self.assertRaisesRegex(FrameCoordinateError, "client_origin"):
            transform.screen_to_design(PixelPoint(500, 500))
        with self.assertRaisesRegex(FrameCoordinateError, "client_origin"):
            transform.image_to_screen(PixelPoint(100, 100))
        with self.assertRaisesRegex(FrameCoordinateError, "client_origin"):
            transform.screen_to_image(PixelPoint(500, 500))

    def test_invalid_transform_invariants_are_rejected(self) -> None:
        # view 越出 content。
        with self.assertRaises(ValueError):
            FrameTransform(
                source_size=PixelSize(1922, 1112),
                content_rect=PixelRect(1, 31, 1920, 1080),
                view_rect=PixelRect(0, 0, 1920, 1080),
                scale=1.0,
            )
        # content 越出 source。
        with self.assertRaises(ValueError):
            FrameTransform.for_content(
                PixelSize(1920, 1080), PixelRect(1, 0, 1920, 1080)
            )
        # scale 不是 cover 缩放。
        with self.assertRaises(ValueError):
            FrameTransform(
                source_size=PixelSize(2560, 1440),
                content_rect=PixelRect(0, 0, 2560, 1440),
                view_rect=PixelRect(0, 0, 2560, 1440),
                scale=1.0,
            )
        # 16:10 的 view 没有居中（偏上 60px）。
        with self.assertRaises(ValueError):
            FrameTransform(
                source_size=PixelSize(1920, 1200),
                content_rect=PixelRect(0, 0, 1920, 1200),
                view_rect=PixelRect(0, 0, 1920, 1080),
                scale=1.0,
            )
        # view 尺寸与 scale 不一致。
        with self.assertRaises(ValueError):
            FrameTransform(
                source_size=PixelSize(1920, 1200),
                content_rect=PixelRect(0, 0, 1920, 1200),
                view_rect=PixelRect(0, 60, 1000, 1080),
                scale=1.0,
            )

    def test_design_point_that_maps_negative_is_rejected(self) -> None:
        transform: FrameTransform = FrameTransform.for_content(
            PixelSize(1920, 1080), PixelRect(0, 0, 1920, 1080)
        )
        with self.assertRaises(ValueError):
            transform.design_to_image(DesignPoint(-1.0, 0.0))
        with self.assertRaises(ValueError):
            transform.image_to_screen(PixelPoint(50, 50))  # 无 client_origin

    def test_screen_mapping_accounts_for_content_offset(self) -> None:
        # 1922×1112 带 1px 边框 + 31px 标题栏：content 原点 (1,31) 对应屏幕 client_origin。
        transform: FrameTransform = FrameTransform.for_content(
            PixelSize(1922, 1112),
            PixelRect(1, 31, 1920, 1080),
            client_origin=PixelPoint(349, 53),
        )
        self.assertEqual(
            transform.design_to_screen(DesignPoint(0.0, 0.0)), PixelPoint(349, 53)
        )
        self.assertEqual(
            transform.design_to_screen(DesignPoint(1920.0, 1080.0)),
            PixelPoint(2269, 1133),
        )
        self.assertEqual(
            transform.screen_to_image(PixelPoint(349, 53)), PixelPoint(1, 31)
        )
        self.assertEqual(
            transform.image_to_screen(PixelPoint(1, 31)), PixelPoint(349, 53)
        )
        self.assertEqual(
            transform.screen_to_design(PixelPoint(349, 53)), DesignPoint(0.0, 0.0)
        )

    def test_screen_mapping_for_arbitrary_client_origins(self) -> None:
        source_size: PixelSize = PixelSize(1922, 1112)
        content_rect: PixelRect = PixelRect(1, 31, 1920, 1080)
        origins: tuple[PixelPoint, ...] = (
            PixelPoint(0, 0),
            PixelPoint(1, 1),
            PixelPoint(349, 53),
            PixelPoint(1920, 1080),
            PixelPoint(5000, 3000),
        )
        for origin in origins:
            with self.subTest(origin=origin):
                transform: FrameTransform = FrameTransform.for_content(
                    source_size, content_rect, client_origin=origin
                )
                self.assertEqual(
                    transform.design_to_screen(DesignPoint(0.0, 0.0)), origin
                )
                for image_point in (
                    PixelPoint(1, 31),
                    PixelPoint(960, 540),
                    PixelPoint(1920, 1110),
                ):
                    screen_point: PixelPoint = transform.image_to_screen(image_point)
                    self.assertEqual(
                        transform.screen_to_image(screen_point), image_point
                    )
                for design in _design_roundtrip_points():
                    screen_point: PixelPoint = transform.design_to_screen(design)
                    back: DesignPoint = transform.screen_to_design(screen_point)
                    self.assertEqual(transform.design_to_screen(back), screen_point)
                    self.assertLessEqual(abs(back.x - design.x), 0.5 + 1e-6)
                    self.assertLessEqual(abs(back.y - design.y), 0.5 + 1e-6)


class NormalizeFrameTest(unittest.TestCase):
    def test_1920x1080_identity_preserves_pixels_and_metadata(self) -> None:
        source: Image.Image = Image.new("RGB", (1920, 1080), (11, 22, 33))
        source.putpixel((0, 0), (1, 2, 3))
        source.putpixel((1919, 1079), (4, 5, 6))
        source.putpixel((960, 540), (7, 8, 9))
        captured_at: datetime = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
        quality: FrameQuality = FrameQuality(
            notes=("unit-test",), source=FrameSource.SCREEN
        )
        frame: Frame = normalize_frame(
            source,
            PixelRect(0, 0, 1920, 1080),
            client_origin=PixelPoint(10, 20),
            frame_id=7,
            batch_id=3,
            captured_at=captured_at,
            quality=quality,
        )
        self.assertEqual(frame.frame_id, 7)
        self.assertEqual(frame.batch_id, 3)
        self.assertEqual(frame.captured_at, captured_at)
        self.assertEqual(frame.quality, quality)
        self.assertEqual(frame.image.size, (1920, 1080))
        self.assertEqual(frame.image.mode, "RGB")
        self.assertIsNot(frame.image, source)
        self.assertEqual(frame.image.getpixel((0, 0)), (1, 2, 3))
        self.assertEqual(frame.image.getpixel((1919, 1079)), (4, 5, 6))
        self.assertEqual(frame.image.getpixel((960, 540)), (7, 8, 9))
        self.assertEqual(frame.transform.view_rect, PixelRect(0, 0, 1920, 1080))
        self.assertEqual(frame.transform.scale, 1.0)
        self.assertEqual(frame.transform.client_origin, PixelPoint(10, 20))
        self.assertEqual(
            frame.transform.design_to_screen(DesignPoint(0.0, 0.0)),
            PixelPoint(10, 20),
        )
        self.assertTrue(frame.is_trustworthy)

    def test_rgba_source_is_converted_to_rgb(self) -> None:
        source: Image.Image = Image.new("RGBA", (1920, 1080), (1, 2, 3, 255))
        frame: Frame = normalize_frame(source, PixelRect(0, 0, 1920, 1080))
        self.assertEqual(frame.image.mode, "RGB")
        self.assertEqual(frame.image.getpixel((0, 0)), (1, 2, 3))
        self.assertEqual(frame.transform.client_origin, None)

    def test_bordered_1922x1112_crops_to_content(self) -> None:
        source: Image.Image = Image.new("RGB", (1922, 1112), (250, 0, 0))
        source.paste(Image.new("RGB", (1920, 1080), (0, 200, 0)), (1, 31))
        frame: Frame = normalize_frame(
            source, PixelRect(1, 31, 1920, 1080)
        )
        self.assertEqual(frame.transform.view_rect, PixelRect(1, 31, 1920, 1080))
        self.assertEqual(frame.transform.scale, 1.0)
        self.assertEqual(frame.image.getpixel((0, 0)), (0, 200, 0))
        self.assertEqual(frame.image.getpixel((1919, 0)), (0, 200, 0))
        self.assertEqual(frame.image.getpixel((0, 1079)), (0, 200, 0))
        self.assertEqual(frame.image.getpixel((1919, 1079)), (0, 200, 0))
        self.assertEqual(frame.image.getpixel((960, 540)), (0, 200, 0))

    def test_16_10_center_crop_removes_top_and_bottom(self) -> None:
        source: Image.Image = Image.new("RGB", (1920, 1200), (200, 0, 0))
        source.paste(Image.new("RGB", (1920, 1080), (0, 180, 0)), (0, 60))
        frame: Frame = normalize_frame(source, PixelRect(0, 0, 1920, 1200))
        self.assertEqual(frame.transform.scale, 1.0)
        self.assertEqual(frame.transform.view_rect, PixelRect(0, 60, 1920, 1080))
        for xy in ((0, 0), (1919, 0), (0, 1079), (1919, 1079), (960, 540)):
            self.assertEqual(frame.image.getpixel(xy), (0, 180, 0))

    def test_ultrawide_center_crop_and_downscale(self) -> None:
        source: Image.Image = Image.new("RGB", (3440, 1440), (200, 0, 0))
        source.paste(Image.new("RGB", (2560, 1440), (0, 180, 0)), (440, 0))
        frame: Frame = normalize_frame(source, PixelRect(0, 0, 3440, 1440))
        self.assertEqual(frame.image.size, (1920, 1080))
        self.assertEqual(frame.transform.view_rect, PixelRect(440, 0, 2560, 1440))
        self.assertAlmostEqual(frame.transform.scale, 2560 / 1920, places=9)
        for xy in ((0, 0), (1919, 0), (0, 1079), (1919, 1079), (960, 540)):
            self.assertEqual(frame.image.getpixel(xy), (0, 180, 0))

    def test_2560x1440_downscale_keeps_quadrant_orientation(self) -> None:
        source: Image.Image = Image.new("RGB", (2560, 1440), (0, 0, 0))
        source.paste(Image.new("RGB", (1280, 720), (200, 0, 0)), (0, 0))
        source.paste(Image.new("RGB", (1280, 720), (0, 200, 0)), (1280, 0))
        source.paste(Image.new("RGB", (1280, 720), (0, 0, 200)), (0, 720))
        source.paste(Image.new("RGB", (1280, 720), (200, 200, 0)), (1280, 720))
        frame: Frame = normalize_frame(source, PixelRect(0, 0, 2560, 1440))
        self.assertEqual(frame.transform.view_rect, PixelRect(0, 0, 2560, 1440))
        self.assertAlmostEqual(frame.transform.scale, 4 / 3, places=9)
        self.assertEqual(frame.image.getpixel((20, 20)), (200, 0, 0))
        self.assertEqual(frame.image.getpixel((1900, 20)), (0, 200, 0))
        self.assertEqual(frame.image.getpixel((20, 1060)), (0, 0, 200))
        self.assertEqual(frame.image.getpixel((1900, 1060)), (200, 200, 0))

    def test_1280x720_upscale_keeps_quadrant_orientation(self) -> None:
        source: Image.Image = Image.new("RGB", (1280, 720), (0, 0, 0))
        source.paste(Image.new("RGB", (640, 360), (200, 0, 0)), (0, 0))
        source.paste(Image.new("RGB", (640, 360), (0, 200, 0)), (640, 0))
        source.paste(Image.new("RGB", (640, 360), (0, 0, 200)), (0, 360))
        source.paste(Image.new("RGB", (640, 360), (200, 200, 0)), (640, 360))
        frame: Frame = normalize_frame(source, PixelRect(0, 0, 1280, 720))
        self.assertEqual(frame.image.size, (1920, 1080))
        self.assertEqual(frame.transform.view_rect, PixelRect(0, 0, 1280, 720))
        self.assertAlmostEqual(frame.transform.scale, 2 / 3, places=9)
        self.assertEqual(frame.image.getpixel((20, 20)), (200, 0, 0))
        self.assertEqual(frame.image.getpixel((1900, 20)), (0, 200, 0))
        self.assertEqual(frame.image.getpixel((20, 1060)), (0, 0, 200))
        self.assertEqual(frame.image.getpixel((1900, 1060)), (200, 200, 0))

    def test_defaults_are_utc_and_trustworthy(self) -> None:
        before: datetime = datetime.now(timezone.utc)
        frame: Frame = normalize_frame(
            Image.new("RGB", (1920, 1080), (0, 0, 0)),
            PixelRect(0, 0, 1920, 1080),
        )
        after: datetime = datetime.now(timezone.utc)
        self.assertIsNotNone(frame.captured_at.tzinfo)
        self.assertEqual(frame.captured_at.utcoffset(), timedelta(0))
        self.assertGreaterEqual(frame.captured_at, before)
        self.assertLessEqual(frame.captured_at, after)
        self.assertEqual(frame.frame_id, 0)
        self.assertEqual(frame.batch_id, 0)
        self.assertEqual(frame.quality, FrameQuality())
        self.assertEqual(frame.quality.source, FrameSource.UNKNOWN)
        self.assertEqual(frame.quality.notes, ())
        self.assertTrue(frame.is_trustworthy)

    def test_aware_non_utc_captured_at_is_normalized_to_utc(self) -> None:
        tz: timezone = timezone(timedelta(hours=8))
        provided: datetime = datetime(2026, 2, 3, 4, 5, 6, tzinfo=tz)
        frame: Frame = normalize_frame(
            Image.new("RGB", (1920, 1080), (0, 0, 0)),
            PixelRect(0, 0, 1920, 1080),
            captured_at=provided,
        )
        self.assertEqual(frame.captured_at, provided)
        self.assertEqual(frame.captured_at.utcoffset(), timedelta(0))
        self.assertEqual(frame.captured_at.hour, 20)

    def test_naive_captured_at_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            normalize_frame(
                Image.new("RGB", (1920, 1080), (0, 0, 0)),
                PixelRect(0, 0, 1920, 1080),
                captured_at=datetime(2026, 1, 1, 0, 0, 0),
            )

    def test_invalid_content_rect_and_frame_metadata_are_rejected(self) -> None:
        image: Image.Image = Image.new("RGB", (1920, 1080), (0, 0, 0))
        with self.assertRaises(ValueError):
            normalize_frame(image, PixelRect(1, 0, 1920, 1080))
        with self.assertRaises(ValueError):
            normalize_frame(image, PixelRect(0, 1, 1920, 1080))
        with self.assertRaises(ValueError):
            normalize_frame(image, PixelRect(0, 0, 1920, 1080), frame_id=-1)
        with self.assertRaises(ValueError):
            normalize_frame(image, PixelRect(0, 0, 1920, 1080), batch_id=-1)


class FrameValidationTest(unittest.TestCase):
    def test_frame_requires_rgb_1920x1080(self) -> None:
        base: Frame = _make_frame()
        with self.assertRaises(ValueError):
            Frame(
                frame_id=0,
                batch_id=0,
                captured_at=base.captured_at,
                image=Image.new("RGBA", (1920, 1080)),
                transform=base.transform,
                quality=base.quality,
            )
        with self.assertRaises(ValueError):
            Frame(
                frame_id=0,
                batch_id=0,
                captured_at=base.captured_at,
                image=Image.new("RGB", (1919, 1080)),
                transform=base.transform,
                quality=base.quality,
            )
        with self.assertRaises(ValueError):
            Frame(
                frame_id=0,
                batch_id=0,
                captured_at=datetime(2026, 1, 1, 0, 0, 0),
                image=base.image,
                transform=base.transform,
                quality=base.quality,
            )
        with self.assertRaises(ValueError):
            Frame(
                frame_id=-1,
                batch_id=0,
                captured_at=base.captured_at,
                image=base.image,
                transform=base.transform,
                quality=base.quality,
            )

    def test_frame_repr_and_equality_ignore_pil_image(self) -> None:
        base: Frame = _make_frame()
        other_image: Image.Image = Image.new("RGB", (1920, 1080), (99, 98, 97))
        other: Frame = Frame(
            frame_id=base.frame_id,
            batch_id=base.batch_id,
            captured_at=base.captured_at,
            image=other_image,
            transform=base.transform,
            quality=base.quality,
        )
        self.assertEqual(base, other)
        self.assertNotEqual(base.image.tobytes(), other.image.tobytes())
        self.assertNotIn("PIL.Image.Image", repr(base))

    def test_frame_quality_validation_and_trust(self) -> None:
        self.assertTrue(FrameQuality().is_trustworthy)
        self.assertFalse(FrameQuality(window_ok=False).is_trustworthy)
        self.assertFalse(FrameQuality(foreground=False).is_trustworthy)
        self.assertFalse(FrameQuality(stable=False).is_trustworthy)
        self.assertTrue(
            FrameQuality(notes=("ok",), source=FrameSource.FILE).is_trustworthy
        )
        with self.assertRaises(ValueError):
            FrameQuality(notes=("",))


class FixtureFrameTest(unittest.TestCase):
    @unittest.skipUnless(NEW_SHOT_PATH.is_file(), "缺少新截图夹具")
    def test_new_shot_content_rect_matches_border(self) -> None:
        with Image.open(NEW_SHOT_PATH) as source:
            self.assertEqual(source.size, (1922, 1112))
            self.assertEqual(source.mode, "RGBA")
            rgb: Image.Image = source.convert("RGB")
        # 1px 边框 + 顶部 31px 标题栏：content=(1,31,1920,1080) 恰好是游戏画面。
        self.assertNotEqual(rgb.getpixel((0, 200)), rgb.getpixel((1, 200)))
        self.assertNotEqual(rgb.getpixel((1921, 200)), rgb.getpixel((1920, 200)))
        self.assertNotEqual(rgb.getpixel((10, 30)), rgb.getpixel((10, 31)))
        self.assertNotEqual(rgb.getpixel((10, 1111)), rgb.getpixel((10, 1110)))
        # 内容四角与边框不同，说明裁剪出的确定是客户区而不是边框/标题栏。
        self.assertNotEqual(rgb.getpixel((1, 31)), rgb.getpixel((0, 31)))

    @unittest.skipUnless(NEW_SHOT_PATH.is_file(), "缺少新截图夹具")
    def test_new_shot_loads_1920x1080_and_matches_source_corners(self) -> None:
        with Image.open(NEW_SHOT_PATH) as source:
            original: Image.Image = source.convert("RGB")
        frame: Frame = load_frame_file(
            NEW_SHOT_PATH,
            PixelRect(1, 31, 1920, 1080),
            client_origin=PixelPoint(349, 53),
            frame_id=7,
            batch_id=8,
        )
        self.assertEqual(frame.frame_id, 7)
        self.assertEqual(frame.batch_id, 8)
        self.assertEqual(frame.image.size, (1920, 1080))
        self.assertEqual(frame.image.mode, "RGB")
        self.assertEqual(frame.transform.source_size, PixelSize(1922, 1112))
        self.assertEqual(frame.transform.content_rect, PixelRect(1, 31, 1920, 1080))
        self.assertEqual(frame.transform.view_rect, PixelRect(1, 31, 1920, 1080))
        self.assertEqual(frame.transform.scale, 1.0)
        self.assertEqual(frame.quality.source, FrameSource.FILE)
        self.assertTrue(frame.is_trustworthy)
        self.assertIsNotNone(frame.captured_at.tzinfo)

        corner_pairs: tuple[tuple[tuple[int, int], tuple[int, int]], ...] = (
            ((1, 31), (0, 0)),
            ((1920, 31), (1919, 0)),
            ((1, 1110), (0, 1079)),
            ((1920, 1110), (1919, 1079)),
            ((960, 540), (959, 509)),
        )
        for source_xy, frame_xy in corner_pairs:
            self.assertEqual(
                frame.image.getpixel(frame_xy),
                original.getpixel(source_xy),
                f"归一化后 {frame_xy} 应等于原图 {source_xy}",
            )
        self.assertEqual(
            frame.transform.design_to_screen(DesignPoint(960.0, 540.0)),
            PixelPoint(349 + 960, 53 + 540),
        )
        self.assertEqual(
            frame.transform.screen_to_design(PixelPoint(349 + 960, 53 + 540)),
            DesignPoint(960.0, 540.0),
        )

    @unittest.skipUnless(NEW_SHOT_PATH.is_file(), "缺少新截图夹具")
    def test_already_cropped_client_area_matches_full_load(self) -> None:
        with Image.open(NEW_SHOT_PATH) as source:
            cropped: Image.Image = source.convert("RGB").crop((1, 31, 1921, 1111))
        frame_full: Frame = load_frame_file(
            NEW_SHOT_PATH,
            PixelRect(1, 31, 1920, 1080),
            client_origin=PixelPoint(349, 53),
        )
        frame_cropped: Frame = normalize_frame(
            cropped,
            PixelRect(0, 0, 1920, 1080),
            client_origin=PixelPoint(349, 53),
        )
        self.assertEqual(frame_cropped.transform.source_size, PixelSize(1920, 1080))
        self.assertEqual(
            frame_cropped.transform.content_rect, PixelRect(0, 0, 1920, 1080)
        )
        self.assertEqual(frame_cropped.image.tobytes(), frame_full.image.tobytes())
        self.assertEqual(
            frame_cropped.transform.design_to_screen(DesignPoint(960.0, 540.0)),
            frame_full.transform.design_to_screen(DesignPoint(960.0, 540.0)),
        )

    @unittest.skipUnless(OLD_SHOT_PATH.is_file(), "缺少旧截图夹具")
    def test_old_2560x1440_shot_is_scaled_to_1080p(self) -> None:
        with Image.open(OLD_SHOT_PATH) as source:
            self.assertEqual(source.size, (2560, 1440))
            original: Image.Image = source.convert("RGB")
        frame: Frame = load_frame_file(OLD_SHOT_PATH, PixelRect(0, 0, 2560, 1440))
        self.assertEqual(frame.image.size, (1920, 1080))
        self.assertEqual(frame.image.mode, "RGB")
        self.assertEqual(frame.transform.source_size, PixelSize(2560, 1440))
        self.assertEqual(frame.transform.content_rect, PixelRect(0, 0, 2560, 1440))
        self.assertEqual(frame.transform.view_rect, PixelRect(0, 0, 2560, 1440))
        self.assertAlmostEqual(frame.transform.scale, 4 / 3, places=9)
        self.assertEqual(frame.quality.source, FrameSource.FILE)
        # 16:9 全幅缩放应与直接 resize 结果逐字节一致（无额外裁边/拉伸）。
        expected: Image.Image = original.resize(
            (1920, 1080), Image.Resampling.LANCZOS
        )
        self.assertEqual(frame.image.tobytes(), expected.tobytes())


class CaptureTest(unittest.TestCase):
    def test_capture_outcome_validation(self) -> None:
        window: LocatedWindow = _sample_window()
        frame: Frame = _make_frame()
        ok: CaptureOutcome = CaptureOutcome.success(frame, window=window)
        self.assertTrue(ok.ok)
        self.assertEqual(ok.frame, frame)
        self.assertIsNone(ok.error)
        self.assertEqual(ok.window, window)
        failed: CaptureOutcome = CaptureOutcome.failure("没抓到", window=window)
        self.assertFalse(failed.ok)
        self.assertIsNone(failed.frame)
        self.assertEqual(failed.error, "没抓到")
        self.assertEqual(failed.window, window)

        with self.assertRaises(ValueError):
            CaptureOutcome(ok=True)
        with self.assertRaises(ValueError):
            CaptureOutcome(ok=True, frame=frame, error="不该有")
        with self.assertRaises(ValueError):
            CaptureOutcome(ok=False)
        with self.assertRaises(ValueError):
            CaptureOutcome(ok=False, error="")
        with self.assertRaises(ValueError):
            CaptureOutcome(ok=False, error="失败", frame=frame)

    def test_non_foreground_window_is_rejected_without_grabbing(self) -> None:
        window: LocatedWindow = _sample_window(foreground=False)
        calls: list[tuple[tuple[int, int, int, int], bool]] = []

        def fake_grab(
            *,
            bbox: tuple[int, int, int, int],
            all_screens: bool,
        ) -> Image.Image:
            calls.append((bbox, all_screens))
            return Image.new("RGB", (1920, 1080), (1, 2, 3))

        outcome: CaptureOutcome = capture_client(
            window, source=PillowScreenSource(grab=fake_grab)
        )
        self.assertFalse(outcome.ok)
        self.assertIsNone(outcome.frame)
        self.assertIsNotNone(outcome.error)
        self.assertIn("前台", outcome.error or "")
        self.assertEqual(outcome.window, window)
        self.assertEqual(calls, [])

    def test_minimized_window_is_rejected_without_grabbing(self) -> None:
        window: LocatedWindow = _sample_window(foreground=True, minimized=True)
        source: _RecordingSource = _RecordingSource(
            Image.new("RGB", (1920, 1080), (1, 2, 3))
        )
        outcome: CaptureOutcome = capture_client(window, source=source)
        self.assertFalse(outcome.ok)
        self.assertIsNone(outcome.frame)
        self.assertIn("最小化", outcome.error or "")
        self.assertEqual(outcome.window, window)
        self.assertEqual(source.calls, [])

    def test_require_foreground_false_allows_unfocused_but_not_minimized(self) -> None:
        window: LocatedWindow = _sample_window(foreground=False)
        source: _RecordingSource = _RecordingSource(
            Image.new("RGB", (1920, 1080), (7, 8, 9))
        )
        outcome: CaptureOutcome = capture_client(
            window, require_foreground=False, source=source
        )
        self.assertTrue(outcome.ok)
        self.assertEqual(len(source.calls), 1)
        self.assertEqual(source.calls[0], window)
        frame: Frame = _expect_frame(outcome)
        self.assertEqual(frame.image.getpixel((0, 0)), (7, 8, 9))
        self.assertFalse(frame.quality.foreground)
        self.assertFalse(frame.is_trustworthy)

        minimized: LocatedWindow = _sample_window(
            foreground=False, minimized=True
        )
        source2: _RecordingSource = _RecordingSource(
            Image.new("RGB", (1920, 1080), (7, 8, 9))
        )
        rejected: CaptureOutcome = capture_client(
            minimized, require_foreground=False, source=source2
        )
        self.assertFalse(rejected.ok)
        self.assertIn("最小化", rejected.error or "")
        self.assertEqual(source2.calls, [])

    def test_success_with_pillow_source_and_fake_grab(self) -> None:
        window: LocatedWindow = _sample_window()
        calls: list[tuple[tuple[int, int, int, int], bool]] = []

        def fake_grab(
            *,
            bbox: tuple[int, int, int, int],
            all_screens: bool,
        ) -> Image.Image:
            calls.append((bbox, all_screens))
            width: int = bbox[2] - bbox[0]
            height: int = bbox[3] - bbox[1]
            return Image.new("RGBA", (width, height), (11, 22, 33, 255))

        given: datetime = datetime(2026, 5, 6, 7, 8, 9, tzinfo=timezone.utc)
        outcome: CaptureOutcome = capture_client(
            window,
            frame_id=5,
            batch_id=6,
            now=given,
            source=PillowScreenSource(grab=fake_grab),
        )
        self.assertTrue(outcome.ok)
        self.assertIsNone(outcome.error)
        self.assertEqual(outcome.window, window)
        self.assertEqual(calls, [((349, 53, 2269, 1133), True)])
        frame: Frame = _expect_frame(outcome)
        self.assertEqual(frame.frame_id, 5)
        self.assertEqual(frame.batch_id, 6)
        self.assertEqual(frame.captured_at, given)
        self.assertEqual(frame.image.size, (1920, 1080))
        self.assertEqual(frame.image.mode, "RGB")
        self.assertEqual(frame.image.getpixel((0, 0)), (11, 22, 33))
        self.assertEqual(frame.transform.source_size, PixelSize(1920, 1080))
        self.assertEqual(
            frame.transform.content_rect, PixelRect(0, 0, 1920, 1080)
        )
        self.assertEqual(frame.transform.view_rect, PixelRect(0, 0, 1920, 1080))
        self.assertEqual(frame.transform.scale, 1.0)
        self.assertEqual(frame.transform.client_origin, PixelPoint(349, 53))
        self.assertEqual(frame.quality.window_ok, True)
        self.assertEqual(frame.quality.foreground, True)
        # 单次抓屏不是多帧稳定性确认：默认 stable=False，等待调用方/观察器确认。
        self.assertEqual(frame.quality.stable, False)
        self.assertEqual(frame.quality.notes, ())
        self.assertEqual(frame.quality.source, FrameSource.SCREEN)
        self.assertFalse(frame.is_trustworthy)
        self.assertEqual(
            frame.transform.design_to_screen(DesignPoint(0.0, 0.0)),
            PixelPoint(349, 53),
        )
        self.assertEqual(
            frame.transform.design_to_screen(DesignPoint(960.0, 540.0)),
            PixelPoint(1309, 593),
        )

    def test_success_with_custom_source_and_non_1080p_client(self) -> None:
        client_rect: PixelRect = PixelRect(100, 50, 1280, 720)
        window: LocatedWindow = _sample_window(client_rect=client_rect)
        source: ScreenSource = _RecordingSource(
            Image.new("RGB", (1280, 720), (1, 2, 3))
        )
        outcome: CaptureOutcome = capture_client(window, source=source)
        self.assertTrue(outcome.ok)
        frame: Frame = _expect_frame(outcome)
        self.assertEqual(frame.image.size, (1920, 1080))
        self.assertEqual(frame.transform.source_size, PixelSize(1280, 720))
        self.assertEqual(
            frame.transform.content_rect, PixelRect(0, 0, 1280, 720)
        )
        self.assertEqual(frame.transform.view_rect, PixelRect(0, 0, 1280, 720))
        self.assertAlmostEqual(frame.transform.scale, 2 / 3, places=9)
        self.assertEqual(frame.transform.client_origin, PixelPoint(100, 50))
        self.assertEqual(
            frame.transform.design_to_screen(DesignPoint(960.0, 540.0)),
            PixelPoint(740, 410),
        )
        self.assertFalse(frame.is_trustworthy)  # stable=False（单次抓屏）

    def test_grab_exception_becomes_failure_outcome(self) -> None:
        window: LocatedWindow = _sample_window()

        def failing_grab(
            *,
            bbox: tuple[int, int, int, int],
            all_screens: bool,
        ) -> Image.Image:
            raise OSError("模拟屏幕访问失败")

        outcome: CaptureOutcome = capture_client(
            window, source=PillowScreenSource(grab=failing_grab)
        )
        self.assertFalse(outcome.ok)
        self.assertIsNone(outcome.frame)
        self.assertIsNotNone(outcome.error)
        self.assertIn("模拟屏幕访问失败", outcome.error or "")
        self.assertEqual(outcome.window, window)

    def test_wrong_size_grab_becomes_failure_outcome(self) -> None:
        window: LocatedWindow = _sample_window()
        source: _RecordingSource = _RecordingSource(
            Image.new("RGB", (100, 100), (1, 2, 3))
        )
        outcome: CaptureOutcome = capture_client(window, source=source)
        self.assertFalse(outcome.ok)
        self.assertIsNone(outcome.frame)
        self.assertIn("不一致", outcome.error or "")
        self.assertEqual(outcome.window, window)

    def test_invalid_capture_arguments_are_rejected(self) -> None:
        window: LocatedWindow = _sample_window()
        source: _RecordingSource = _RecordingSource(
            Image.new("RGB", (1920, 1080), (1, 2, 3))
        )
        with self.assertRaises(ValueError):
            capture_client(window, frame_id=-1, source=source)
        with self.assertRaises(ValueError):
            capture_client(window, batch_id=-1, source=source)
        with self.assertRaises(ValueError):
            capture_client(
                window,
                now=datetime(2026, 1, 1, 0, 0, 0),
                source=source,
            )
        self.assertEqual(source.calls, [])

    def test_find_and_capture_game_without_window_fails_cleanly(self) -> None:
        with mock.patch(
            "nte_auction.perception.capture.find_game_window", return_value=None
        ):
            outcome: CaptureOutcome = find_and_capture_game()
        self.assertFalse(outcome.ok)
        self.assertIsNone(outcome.frame)
        self.assertIsNone(outcome.window)
        self.assertIn("异环", outcome.error or "")

    def test_find_and_capture_game_with_found_window_uses_source(self) -> None:
        window: LocatedWindow = _sample_window()
        source: _RecordingSource = _RecordingSource(
            Image.new("RGB", (1920, 1080), (4, 5, 6))
        )
        with mock.patch(
            "nte_auction.perception.capture.find_game_window", return_value=window
        ):
            outcome: CaptureOutcome = find_and_capture_game(source=source)
        self.assertTrue(outcome.ok)
        self.assertEqual(outcome.window, window)
        self.assertEqual(len(source.calls), 1)
        self.assertIsInstance(_expect_frame(outcome), Frame)


class WindowLocatorTest(unittest.TestCase):
    def test_located_window_properties_and_validation(self) -> None:
        window: LocatedWindow = _sample_window()
        self.assertEqual(window.client_origin, PixelPoint(349, 53))
        self.assertEqual(window.client_size, PixelSize(1920, 1080))
        self.assertEqual(window.window_rect, PixelRect(341, 22, 1936, 1119))
        self.assertEqual(window.client_rect, PixelRect(349, 53, 1920, 1080))
        with self.assertRaises(ValueError):
            LocatedWindow(
                handle=0,
                title="异环",
                process_id=1,
                process_name="HTGame.exe",
                window_rect=PixelRect(0, 0, 10, 10),
                client_rect=PixelRect(0, 0, 10, 10),
            )
        with self.assertRaises(ValueError):
            LocatedWindow(
                handle=1,
                title="异环",
                process_id=0,
                process_name="HTGame.exe",
                window_rect=PixelRect(0, 0, 10, 10),
                client_rect=PixelRect(0, 0, 10, 10),
            )
    @unittest.skipUnless(window_module.IS_WINDOWS, "Win32 窗口定位仅在 Windows 可用")
    def test_dpi_awareness_is_idempotent_bool(self) -> None:
        first: bool = ensure_dpi_awareness()
        second: bool = ensure_dpi_awareness()
        self.assertIsInstance(first, bool)
        self.assertEqual(first, second)

    def test_non_windows_platform_raises_clear_error(self) -> None:
        with mock.patch.object(window_module, "IS_WINDOWS", False):
            with self.assertRaises(PerceptionPlatformError):
                find_game_windows()
            with self.assertRaises(PerceptionPlatformError):
                find_game_window()
            with self.assertRaises(PerceptionPlatformError):
                ensure_dpi_awareness()

    def test_window_priority_is_foreground_then_unminimized_and_stable(self) -> None:
        foreground: LocatedWindow = _sample_window(foreground=True)
        foreground_minimized: LocatedWindow = _sample_window(
            foreground=True, minimized=True
        )
        background: LocatedWindow = _sample_window(foreground=False)
        background_minimized: LocatedWindow = _sample_window(
            foreground=False, minimized=True
        )
        ordered: list[LocatedWindow] = sorted(
            (background_minimized, foreground_minimized, background, foreground),
            key=window_module._window_sort_key,
        )
        self.assertEqual(
            ordered,
            [foreground, foreground_minimized, background, background_minimized],
        )
        # 同优先级保持原有枚举顺序（稳定排序）。
        background_second: LocatedWindow = replace(
            background, handle=background.handle + 1
        )
        stable: list[LocatedWindow] = sorted(
            (background, background_second),
            key=window_module._window_sort_key,
        )
        self.assertEqual(stable, [background, background_second])

    @unittest.skipUnless(window_module.IS_WINDOWS, "Win32 窗口定位仅在 Windows 可用")
    def test_find_game_windows_readonly_if_game_running(self) -> None:
        windows: tuple[LocatedWindow, ...] = find_game_windows()
        if not windows:
            self.skipTest(
                "当前没有正在运行的异环窗口（HTGame.exe / 标题含“异环”）；"
                "跳过实机只读定位验证"
            )
        for window in windows:
            self.assertGreater(window.handle, 0)
            self.assertGreater(window.process_id, 0)
            matched: bool = (
                GAME_TITLE_KEYWORD in window.title
                or window.process_name.casefold() == GAME_PROCESS_NAME.casefold()
            )
            self.assertTrue(matched, f"窗口不匹配异环条件：{window!r}")
            self.assertEqual(
                window.client_origin,
                PixelPoint(window.client_rect.x, window.client_rect.y),
            )
            self.assertEqual(window.client_size, window.client_rect.size)
            if window.minimized:
                continue
            # 实机窗口：客户区应为 1920×1080，原点在屏幕正坐标。
            self.assertEqual(window.client_size, PixelSize(1920, 1080))
            self.assertGreater(window.client_rect.x, 0)
            self.assertGreater(window.client_rect.y, 0)
            # window_rect 可含不可见边框，但必须包住客户区。
            self.assertLessEqual(window.window_rect.x, window.client_rect.x)
            self.assertLessEqual(window.window_rect.y, window.client_rect.y)
            self.assertGreaterEqual(window.window_rect.right, window.client_rect.right)
            self.assertGreaterEqual(window.window_rect.bottom, window.client_rect.bottom)
        # 前台优先、非最小化优先，且排序稳定。
        priorities: list[tuple[int, int]] = [
            (0 if item.foreground else 1, 1 if item.minimized else 0)
            for item in windows
        ]
        self.assertEqual(priorities, sorted(priorities))
        preferred: LocatedWindow | None = find_game_window()
        self.assertIsNotNone(preferred)
        self.assertEqual(preferred, windows[0])


if __name__ == "__main__":
    unittest.main()
