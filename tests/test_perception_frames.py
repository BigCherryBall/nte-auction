"""感知夹具辅助回归（保留边界项：真实夹具裁剪/缩放辅助验证）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from PIL import Image

from nte_auction.perception.frame import (
    FRAME_HEIGHT,
    FRAME_WIDTH,
    Frame,
    FrameQuality,
    FrameSource,
    frame_from_image,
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


if __name__ == "__main__":
    unittest.main()
