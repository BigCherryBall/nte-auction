"""P3 感知层基础测试：Frame 固定 1920×1080 校验 / Windows 窗口定位 / 只读抓屏。

所有抓屏测试都注入假来源或假 grab 函数，不读取真实桌面；Windows 窗口定位测试
只调用只读 Win32 API，找不到游戏窗口时 skip，绝不激活窗口或发送输入。
"""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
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
    FRAME_HEIGHT,
    FRAME_WIDTH,
    Frame,
    FrameQuality,
    FrameSource,
    PixelPoint,
    PixelRect,
    PixelSize,
    frame_from_image,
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
from tests.perception_fixture_support import (
    load_fixture_frame,
    load_fixture_image,
    load_new_shot_frame,
    load_old_shot_frame,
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


def _make_frame(*, foreground: bool = True) -> Frame:
    return frame_from_image(
        Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), (3, 4, 5)),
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
        self.assertEqual(
            PixelRect(349, 53, FRAME_WIDTH, FRAME_HEIGHT).size,
            PixelSize(FRAME_WIDTH, FRAME_HEIGHT),
        )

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


class FrameFromImageTest(unittest.TestCase):
    def test_1920x1080_identity_preserves_pixels_and_metadata(self) -> None:
        source: Image.Image = Image.new(
            "RGB", (FRAME_WIDTH, FRAME_HEIGHT), (11, 22, 33)
        )
        source.putpixel((0, 0), (1, 2, 3))
        source.putpixel((FRAME_WIDTH - 1, FRAME_HEIGHT - 1), (4, 5, 6))
        source.putpixel((960, 540), (7, 8, 9))
        captured_at: datetime = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
        quality: FrameQuality = FrameQuality(
            notes=("unit-test",), source=FrameSource.SCREEN
        )
        frame: Frame = frame_from_image(
            source,
            frame_id=7,
            batch_id=3,
            captured_at=captured_at,
            quality=quality,
        )
        self.assertEqual(frame.frame_id, 7)
        self.assertEqual(frame.batch_id, 3)
        self.assertEqual(frame.captured_at, captured_at)
        self.assertEqual(frame.quality, quality)
        self.assertEqual(frame.image.size, (FRAME_WIDTH, FRAME_HEIGHT))
        self.assertEqual(frame.image.mode, "RGB")
        self.assertEqual(frame.image.getpixel((0, 0)), (1, 2, 3))
        self.assertEqual(
            frame.image.getpixel((FRAME_WIDTH - 1, FRAME_HEIGHT - 1)), (4, 5, 6)
        )
        self.assertEqual(frame.image.getpixel((960, 540)), (7, 8, 9))
        self.assertFalse(hasattr(frame, "transform"))
        self.assertTrue(frame.is_trustworthy)

    def test_rgba_source_is_converted_to_rgb_without_resizing(self) -> None:
        source: Image.Image = Image.new(
            "RGBA", (FRAME_WIDTH, FRAME_HEIGHT), (1, 2, 3, 255)
        )
        frame: Frame = frame_from_image(source)
        self.assertEqual(frame.image.mode, "RGB")
        self.assertEqual(frame.image.size, (FRAME_WIDTH, FRAME_HEIGHT))
        self.assertEqual(frame.image.getpixel((0, 0)), (1, 2, 3))
        self.assertEqual(
            frame.image.getpixel((FRAME_WIDTH - 1, FRAME_HEIGHT - 1)), (1, 2, 3)
        )
        self.assertIsNot(frame.image, source)

    def test_grayscale_source_is_converted_to_rgb(self) -> None:
        source: Image.Image = Image.new("L", (FRAME_WIDTH, FRAME_HEIGHT), 77)
        frame: Frame = frame_from_image(source)
        self.assertEqual(frame.image.mode, "RGB")
        self.assertEqual(frame.image.size, (FRAME_WIDTH, FRAME_HEIGHT))
        self.assertEqual(frame.image.getpixel((123, 456)), (77, 77, 77))

    def test_non_1920x1080_sizes_are_rejected_without_resize_or_crop(self) -> None:
        # 旧实现会 cover 缩放/裁剪这些尺寸；严格 1080p 后一律明确拒绝，绝不 resize。
        for size in (
            (FRAME_WIDTH - 1, FRAME_HEIGHT),
            (FRAME_WIDTH, FRAME_HEIGHT - 1),
            (1280, 720),
            (1600, 900),
            (2560, 1440),
            (3840, 2160),
            (1922, 1112),
            (1920, 1200),
        ):
            with self.subTest(size=size):
                source: Image.Image = Image.new("RGB", size, (1, 2, 3))
                with self.assertRaises(ValueError) as caught:
                    frame_from_image(source)
                message: str = str(caught.exception)
                self.assertIn("1920×1080", message)
                self.assertIn(f"{size[0]}×{size[1]}", message)

    def test_non_image_input_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "PIL.Image.Image"):
            frame_from_image("not an image")  # type: ignore[arg-type]

    def test_defaults_are_utc_and_trustworthy(self) -> None:
        before: datetime = datetime.now(timezone.utc)
        frame: Frame = frame_from_image(
            Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), (0, 0, 0))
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
        frame: Frame = frame_from_image(
            Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), (0, 0, 0)),
            captured_at=provided,
        )
        self.assertEqual(frame.captured_at, provided)
        self.assertEqual(frame.captured_at.utcoffset(), timedelta(0))
        self.assertEqual(frame.captured_at.hour, 20)

    def test_naive_captured_at_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            frame_from_image(
                Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), (0, 0, 0)),
                captured_at=datetime(2026, 1, 1, 0, 0, 0),
            )

    def test_invalid_frame_metadata_is_rejected(self) -> None:
        image: Image.Image = Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), (0, 0, 0))
        with self.assertRaises(ValueError):
            frame_from_image(image, frame_id=-1)
        with self.assertRaises(ValueError):
            frame_from_image(image, batch_id=-1)
        with self.assertRaises(ValueError):
            frame_from_image(image, frame_id=True)
        with self.assertRaises(ValueError):
            frame_from_image(image, quality="not-quality")  # type: ignore[arg-type]


class FrameValidationTest(unittest.TestCase):
    def test_frame_requires_rgb_1920x1080(self) -> None:
        base: Frame = _make_frame()
        with self.assertRaises(ValueError):
            Frame(
                frame_id=0,
                batch_id=0,
                captured_at=base.captured_at,
                image=Image.new("RGBA", (FRAME_WIDTH, FRAME_HEIGHT)),
                quality=base.quality,
            )
        for size in (
            (FRAME_WIDTH - 1, FRAME_HEIGHT),
            (FRAME_WIDTH, FRAME_HEIGHT - 1),
            (1280, 720),
            (2560, 1440),
            (1922, 1112),
        ):
            with self.subTest(size=size):
                with self.assertRaises(ValueError):
                    Frame(
                        frame_id=0,
                        batch_id=0,
                        captured_at=base.captured_at,
                        image=Image.new("RGB", size),
                        quality=base.quality,
                    )
        with self.assertRaises(ValueError):
            Frame(
                frame_id=0,
                batch_id=0,
                captured_at=datetime(2026, 1, 1, 0, 0, 0),
                image=base.image,
                quality=base.quality,
            )
        with self.assertRaises(ValueError):
            Frame(
                frame_id=-1,
                batch_id=0,
                captured_at=base.captured_at,
                image=base.image,
                quality=base.quality,
            )
        with self.assertRaises(ValueError):
            Frame(
                frame_id=0,
                batch_id=0,
                captured_at=base.captured_at,
                image=base.image,
                quality="not-quality",  # type: ignore[arg-type]
            )

    def test_frame_repr_and_equality_ignore_pil_image(self) -> None:
        base: Frame = _make_frame()
        other_image: Image.Image = Image.new(
            "RGB", (FRAME_WIDTH, FRAME_HEIGHT), (99, 98, 97)
        )
        other: Frame = Frame(
            frame_id=base.frame_id,
            batch_id=base.batch_id,
            captured_at=base.captured_at,
            image=other_image,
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
        with self.assertRaises(ValueError):
            FrameQuality(window_ok=1)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            FrameQuality(notes=["ok"])  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            FrameQuality(source="screen")  # type: ignore[arg-type]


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
    def test_new_shot_helper_loads_1920x1080_and_matches_source_corners(self) -> None:
        with Image.open(NEW_SHOT_PATH) as source:
            original: Image.Image = source.convert("RGB")
        frame: Frame = load_new_shot_frame(
            NEW_SHOT_PATH.name, frame_id=7, batch_id=8
        )
        self.assertEqual(frame.frame_id, 7)
        self.assertEqual(frame.batch_id, 8)
        self.assertEqual(frame.image.size, (FRAME_WIDTH, FRAME_HEIGHT))
        self.assertEqual(frame.image.mode, "RGB")
        self.assertEqual(frame.quality.source, FrameSource.FILE)
        self.assertTrue(frame.quality.stable)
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
                f"裁出的客户区 {frame_xy} 应等于原图 {source_xy}",
            )

    @unittest.skipUnless(NEW_SHOT_PATH.is_file(), "缺少新截图夹具")
    def test_already_cropped_client_area_matches_helper_load(self) -> None:
        with Image.open(NEW_SHOT_PATH) as source:
            cropped: Image.Image = source.convert("RGB").crop((1, 31, 1921, 1111))
        frame_full: Frame = load_new_shot_frame(NEW_SHOT_PATH.name)
        frame_cropped: Frame = frame_from_image(
            cropped, quality=FrameQuality(source=FrameSource.FILE)
        )
        self.assertEqual(frame_cropped.image.size, (FRAME_WIDTH, FRAME_HEIGHT))
        self.assertEqual(frame_cropped.image.tobytes(), frame_full.image.tobytes())

    @unittest.skipUnless(OLD_SHOT_PATH.is_file(), "缺少旧截图夹具")
    def test_old_shot_helper_resizes_fixture_to_1920x1080(self) -> None:
        with Image.open(OLD_SHOT_PATH) as source:
            self.assertEqual(source.size, (2560, 1440))
            original: Image.Image = source.convert("RGB")
        frame: Frame = load_old_shot_frame(OLD_SHOT_PATH.name)
        self.assertEqual(frame.image.size, (FRAME_WIDTH, FRAME_HEIGHT))
        self.assertEqual(frame.image.mode, "RGB")
        self.assertEqual(frame.quality.source, FrameSource.FILE)
        # 只有离线夹具辅助会为旧 2560×1440 截图做缩放；生产 frame_from_image 不做。
        expected: Image.Image = original.resize(
            (FRAME_WIDTH, FRAME_HEIGHT), Image.Resampling.LANCZOS
        )
        self.assertEqual(frame.image.tobytes(), expected.tobytes())

    @unittest.skipUnless(OLD_SHOT_PATH.is_file(), "缺少旧截图夹具")
    def test_old_2560x1440_fixture_is_rejected_by_frame_from_image(self) -> None:
        with Image.open(OLD_SHOT_PATH) as source:
            original: Image.Image = source.convert("RGB")
        with self.assertRaises(ValueError) as caught:
            frame_from_image(original)
        self.assertIn("1920×1080", str(caught.exception))
        self.assertIn("2560×1440", str(caught.exception))


class FixtureSupportTest(unittest.TestCase):
    def test_load_fixture_image_accepts_1920x1080_as_is(self) -> None:
        source: Image.Image = Image.new(
            "RGB", (FRAME_WIDTH, FRAME_HEIGHT), (0, 0, 0)
        )
        source.putpixel((1, 2), (3, 4, 5))
        with tempfile.TemporaryDirectory() as tmp:
            path: Path = Path(tmp) / "client.png"
            source.save(path)
            loaded: Image.Image = load_fixture_image(path)
        self.assertEqual(loaded.size, (FRAME_WIDTH, FRAME_HEIGHT))
        self.assertEqual(loaded.mode, "RGB")
        self.assertEqual(loaded.getpixel((1, 2)), (3, 4, 5))

    def test_load_fixture_image_rejects_unsupported_size(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path: Path = Path(tmp) / "small.png"
            Image.new("RGB", (1280, 720), (1, 2, 3)).save(path)
            with self.assertRaises(ValueError) as caught:
                load_fixture_image(path)
        self.assertIn("1280×720", str(caught.exception))

    @unittest.skipUnless(NEW_SHOT_PATH.is_file(), "缺少新截图夹具")
    def test_load_fixture_frame_reads_1922x1112_fixture_with_metadata(self) -> None:
        frame: Frame = load_fixture_frame(
            NEW_SHOT_PATH, frame_id=9, batch_id=4, stable=False
        )
        self.assertEqual(frame.image.size, (FRAME_WIDTH, FRAME_HEIGHT))
        self.assertEqual(frame.image.mode, "RGB")
        self.assertEqual((frame.frame_id, frame.batch_id), (9, 4))
        self.assertEqual(frame.quality.source, FrameSource.FILE)
        self.assertFalse(frame.quality.stable)
        self.assertFalse(frame.is_trustworthy)
        self.assertIsNotNone(frame.captured_at.tzinfo)

    @unittest.skipUnless(OLD_SHOT_PATH.is_file(), "缺少旧截图夹具")
    def test_load_fixture_image_resizes_old_2560x1440_fixture(self) -> None:
        image: Image.Image = load_fixture_image(OLD_SHOT_PATH)
        self.assertEqual(image.size, (FRAME_WIDTH, FRAME_HEIGHT))
        self.assertEqual(image.mode, "RGB")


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
        self.assertEqual(frame.image.size, (FRAME_WIDTH, FRAME_HEIGHT))
        self.assertEqual(frame.image.mode, "RGB")
        self.assertEqual(frame.image.getpixel((0, 0)), (11, 22, 33))
        self.assertEqual(
            frame.image.getpixel((FRAME_WIDTH - 1, FRAME_HEIGHT - 1)),
            (11, 22, 33),
        )
        self.assertFalse(hasattr(frame, "transform"))
        self.assertEqual(frame.quality.window_ok, True)
        self.assertEqual(frame.quality.foreground, True)
        # 单次抓屏不是多帧稳定性确认：默认 stable=False，等待调用方/观察器确认。
        self.assertEqual(frame.quality.stable, False)
        self.assertEqual(frame.quality.notes, ())
        self.assertEqual(frame.quality.source, FrameSource.SCREEN)
        self.assertFalse(frame.is_trustworthy)

    def test_non_1920x1080_client_is_rejected_before_grabbing(self) -> None:
        for size in (
            (1280, 720),
            (1600, 900),
            (2560, 1440),
            (3840, 2160),
            (1920, 1079),
            (1919, 1080),
            (1920, 1200),
            (1922, 1112),
        ):
            with self.subTest(size=size):
                window: LocatedWindow = _sample_window(
                    client_rect=PixelRect(100, 50, size[0], size[1])
                )
                calls: list[tuple[tuple[int, int, int, int], bool]] = []

                def fake_grab(
                    *,
                    bbox: tuple[int, int, int, int],
                    all_screens: bool,
                ) -> Image.Image:
                    calls.append((bbox, all_screens))
                    return Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), (1, 2, 3))

                outcome: CaptureOutcome = capture_client(
                    window, source=PillowScreenSource(grab=fake_grab)
                )
                self.assertFalse(outcome.ok)
                self.assertIsNone(outcome.frame)
                self.assertIsNotNone(outcome.error)
                self.assertIn("1920×1080", outcome.error or "")
                self.assertIn(f"{size[0]}×{size[1]}", outcome.error or "")
                self.assertEqual(outcome.window, window)
                self.assertEqual(calls, [])

    def test_non_1920x1080_client_is_rejected_even_when_background_allowed(self) -> None:
        window: LocatedWindow = _sample_window(
            foreground=False, client_rect=PixelRect(100, 50, 1280, 720)
        )
        source: _RecordingSource = _RecordingSource(
            Image.new("RGB", (1280, 720), (1, 2, 3))
        )
        outcome: CaptureOutcome = capture_client(
            window, require_foreground=False, source=source
        )
        self.assertFalse(outcome.ok)
        self.assertIsNone(outcome.frame)
        self.assertIn("1920×1080", outcome.error or "")
        self.assertEqual(source.calls, [])

    def test_capture_keeps_grabbed_pixels_without_resizing(self) -> None:
        window: LocatedWindow = _sample_window()
        grabbed: Image.Image = Image.new(
            "RGB", (FRAME_WIDTH, FRAME_HEIGHT), (0, 0, 0)
        )
        grabbed.putpixel((0, 0), (200, 0, 0))
        grabbed.putpixel((FRAME_WIDTH - 1, 0), (0, 200, 0))
        grabbed.putpixel((0, FRAME_HEIGHT - 1), (0, 0, 200))
        grabbed.putpixel((FRAME_WIDTH - 1, FRAME_HEIGHT - 1), (200, 200, 0))
        grabbed.putpixel((960, 540), (12, 34, 56))
        outcome: CaptureOutcome = capture_client(
            window, source=_RecordingSource(grabbed)
        )
        self.assertTrue(outcome.ok)
        frame: Frame = _expect_frame(outcome)
        self.assertEqual(frame.image.size, (FRAME_WIDTH, FRAME_HEIGHT))
        self.assertEqual(frame.image.getpixel((0, 0)), (200, 0, 0))
        self.assertEqual(frame.image.getpixel((FRAME_WIDTH - 1, 0)), (0, 200, 0))
        self.assertEqual(frame.image.getpixel((0, FRAME_HEIGHT - 1)), (0, 0, 200))
        self.assertEqual(
            frame.image.getpixel((FRAME_WIDTH - 1, FRAME_HEIGHT - 1)),
            (200, 200, 0),
        )
        self.assertEqual(frame.image.getpixel((960, 540)), (12, 34, 56))

    def test_explicit_quality_is_preserved_on_captured_frame(self) -> None:
        window: LocatedWindow = _sample_window()
        quality: FrameQuality = FrameQuality(
            window_ok=True,
            foreground=True,
            stable=True,
            notes=("two-frame-stable",),
            source=FrameSource.SCREEN,
        )
        outcome: CaptureOutcome = capture_client(
            window,
            source=_RecordingSource(
                Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), (1, 2, 3))
            ),
            quality=quality,
        )
        self.assertTrue(outcome.ok)
        frame: Frame = _expect_frame(outcome)
        self.assertEqual(frame.quality, quality)
        self.assertTrue(frame.is_trustworthy)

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
        for size in (
            (100, 100),
            (1280, 720),
            (1600, 900),
            (2560, 1440),
            (1922, 1112),
            (1920, 1079),
        ):
            with self.subTest(size=size):
                source: _RecordingSource = _RecordingSource(
                    Image.new("RGB", size, (1, 2, 3))
                )
                outcome: CaptureOutcome = capture_client(window, source=source)
                self.assertFalse(outcome.ok)
                self.assertIsNone(outcome.frame)
                self.assertIn("不一致", outcome.error or "")
                self.assertIn("1920×1080", outcome.error or "")
                self.assertEqual(outcome.window, window)
                self.assertEqual(len(source.calls), 1)

    def test_non_image_grab_result_becomes_failure_outcome(self) -> None:
        class _NotAnImageSource:
            def capture(self, window: LocatedWindow) -> object:
                return "not an image"

        outcome: CaptureOutcome = capture_client(
            _sample_window(),
            source=_NotAnImageSource(),  # type: ignore[arg-type]
        )
        self.assertFalse(outcome.ok)
        self.assertIsNone(outcome.frame)
        self.assertIn("不是 PIL.Image", outcome.error or "")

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

    def test_find_and_capture_game_rejects_non_1920x1080_window_before_grab(self) -> None:
        window: LocatedWindow = _sample_window(
            client_rect=PixelRect(100, 50, 1280, 720)
        )
        source: _RecordingSource = _RecordingSource(
            Image.new("RGB", (1280, 720), (4, 5, 6))
        )
        with mock.patch(
            "nte_auction.perception.capture.find_game_window", return_value=window
        ):
            outcome: CaptureOutcome = find_and_capture_game(source=source)
        self.assertFalse(outcome.ok)
        self.assertIsNone(outcome.frame)
        self.assertEqual(outcome.window, window)
        self.assertEqual(source.calls, [])
        self.assertIn("1920×1080", outcome.error or "")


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
