"""感知只读观察 CLI 的入口与记录测试（少量真实 OCR）。"""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from PIL import Image

from nte_auction.perception.capture import CaptureOutcome
from nte_auction.perception.frame import PixelRect
from nte_auction.perception.observe import (
    ObservedCapture,
    infer_content_rect,
    main,
    parse_content_rect,
)

from tests.perception_fixture_support import NEW_SHOT_DIR


class ContentRectAndCliTest(unittest.TestCase):
    def test_content_rect_helpers(self) -> None:
        self.assertEqual(
            infer_content_rect(Image.new("RGB", (1922, 1112))),
            PixelRect(1, 31, 1920, 1080),
        )
        self.assertEqual(
            infer_content_rect(Image.new("RGB", (2560, 1440))),
            PixelRect(0, 0, 2560, 1440),
        )
        with self.assertRaises(ValueError):
            infer_content_rect(Image.new("RGB", (800, 600)))
        self.assertEqual(
            parse_content_rect("1,31,1920,1080"),
            PixelRect(1, 31, 1920, 1080),
        )
        with self.assertRaises(ValueError):
            parse_content_rect("1,31,1920")

    def test_image_mode_records_report_and_normalized_frame(self) -> None:
        image_path: Path = NEW_SHOT_DIR / "拍卖主界面.png"
        with tempfile.TemporaryDirectory() as tmp:
            record_dir: Path = Path(tmp) / "records"
            output: io.StringIO = io.StringIO()
            with redirect_stdout(output), redirect_stderr(io.StringIO()):
                code: int = main(
                    ["--image", str(image_path), "--record-dir", str(record_dir)]
                )
            self.assertEqual(code, 0)
            text: str = output.getvalue()
            self.assertIn("page=auction_home round_no=0", text)
            self.assertIn("quality: source=file", text)
            self.assertIn("venue=真珠场", text)
            self.assertTrue((record_dir / "observation_frame.png").is_file())
            report_text: str = (
                record_dir / "observation_report.txt"
            ).read_text(encoding="utf-8")
            self.assertIn("page=auction_home", report_text)
            with Image.open(record_dir / "observation_frame.png") as recorded:
                self.assertEqual(recorded.size, (1920, 1080))

    def test_live_failure_returns_nonzero_and_reports_reason(self) -> None:
        failed: ObservedCapture = ObservedCapture(
            capture=CaptureOutcome.failure("模拟：窗口不在前台"),
            observation=None,
        )
        stderr: io.StringIO = io.StringIO()
        with mock.patch(
            "nte_auction.perception.observe.observe_live", return_value=failed
        ):
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                code: int = main(["--live"])
        self.assertEqual(code, 1)
        self.assertIn("窗口不在前台", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
