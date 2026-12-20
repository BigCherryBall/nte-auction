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
from nte_auction.perception.observe import ObservedCapture, main

from tests.perception_fixture_support import load_new_shot


class ObserveCliTest(unittest.TestCase):
    def test_image_mode_records_report_and_frame(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            image_path: Path = Path(tmp) / "home_1920x1080.png"
            load_new_shot("拍卖主界面.png").save(image_path)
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

    def test_image_mode_rejects_non_1080p_screenshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            image_path: Path = Path(tmp) / "wrong_size.png"
            Image.new("RGB", (1280, 720), (0, 0, 0)).save(image_path)
            stderr: io.StringIO = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
                code: int = main(["--image", str(image_path)])
            self.assertEqual(code, 1)
            self.assertIn("1920×1080", stderr.getvalue())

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
