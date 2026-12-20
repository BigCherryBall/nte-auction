"""实时抓屏的 TOCTOU 复检与只读观察稳定判定测试。"""

from __future__ import annotations

import unittest
from unittest import mock

from PIL import Image

from nte_auction.perception.capture import (
    CaptureOutcome,
    CurrentWindowCheck,
    capture_client,
)
from nte_auction.perception.frame import (
    Frame,
    FrameQuality,
    FrameSource,
    PixelRect,
    frame_from_image,
)
from nte_auction.perception.hud import ReadOnlyInterpreter
from nte_auction.perception.ocr import OcrReader, OcrRegion, OcrToken
from nte_auction.perception.observe import (
    ObservedCapture,
    _mean_abs_difference,
    observe_live,
)
from nte_auction.perception.window import LocatedWindow


def _window(
    *,
    foreground: bool = True,
    minimized: bool = False,
    client_rect: PixelRect | None = None,
) -> LocatedWindow:
    effective_client: PixelRect = (
        client_rect if client_rect is not None else PixelRect(100, 100, 1920, 1080)
    )
    return LocatedWindow(
        handle=4242,
        title="异环  ",
        process_id=13452,
        process_name="HTGame.exe",
        window_rect=PixelRect(0, 0, 1936, 1119),
        client_rect=effective_client,
        foreground=foreground,
        minimized=minimized,
    )


class _CountingSource:
    calls: int

    def __init__(self, image: Image.Image) -> None:
        self.calls = 0
        self._image = image

    def capture(self, window: LocatedWindow) -> Image.Image:
        self.calls += 1
        return self._image.copy()


class LiveCaptureRecheckTest(unittest.TestCase):
    def test_recheck_passes_then_success(self) -> None:
        window = _window()
        source = _CountingSource(Image.new("RGB", (1920, 1080), (3, 4, 5)))
        with mock.patch(
            "nte_auction.perception.capture.recheck_located_window",
            side_effect=[window, window],
        ) as recheck:
            outcome: CaptureOutcome = capture_client(
                window, source=source, validate_current=CurrentWindowCheck.ALWAYS
            )
        self.assertTrue(outcome.ok)
        self.assertEqual(source.calls, 1)
        self.assertEqual(recheck.call_count, 2)

    def test_non_1920x1080_window_is_rejected_before_grab_or_recheck(self) -> None:
        window = _window(client_rect=PixelRect(100, 100, 1280, 720))
        source = _CountingSource(Image.new("RGB", (1280, 720), (3, 4, 5)))
        with mock.patch(
            "nte_auction.perception.capture.recheck_located_window"
        ) as recheck:
            outcome = capture_client(
                window, source=source, validate_current=CurrentWindowCheck.ALWAYS
            )
        self.assertFalse(outcome.ok)
        self.assertIsNone(outcome.frame)
        self.assertEqual(source.calls, 0)
        recheck.assert_not_called()
        self.assertIn("1920×1080", outcome.error or "")
        self.assertIn("1280×720", outcome.error or "")

    def test_window_lost_before_capture_refuses_to_grab(self) -> None:
        window = _window()
        source = _CountingSource(Image.new("RGB", (1920, 1080), (3, 4, 5)))
        with mock.patch(
            "nte_auction.perception.capture.recheck_located_window",
            return_value=None,
        ):
            outcome = capture_client(
                window, source=source, validate_current=CurrentWindowCheck.ALWAYS
            )
        self.assertFalse(outcome.ok)
        self.assertIsNone(outcome.frame)
        self.assertEqual(source.calls, 0)
        self.assertIn("不再匹配", outcome.error or "")

    def test_window_lost_during_capture_discards_frame(self) -> None:
        window = _window()
        source = _CountingSource(Image.new("RGB", (1920, 1080), (3, 4, 5)))
        with mock.patch(
            "nte_auction.perception.capture.recheck_located_window",
            side_effect=[window, None],
        ):
            outcome = capture_client(
                window, source=source, validate_current=CurrentWindowCheck.ALWAYS
            )
        self.assertFalse(outcome.ok)
        self.assertIsNone(outcome.frame)
        self.assertEqual(source.calls, 1)
        self.assertIn("窗口状态变化", outcome.error or "")

    def test_client_geometry_change_before_capture_refuses_to_grab(self) -> None:
        window = _window()
        moved = _window(client_rect=PixelRect(100, 100, 1280, 720))
        source = _CountingSource(Image.new("RGB", (1920, 1080), (3, 4, 5)))
        with mock.patch(
            "nte_auction.perception.capture.recheck_located_window",
            side_effect=[moved],
        ):
            outcome = capture_client(
                window, source=source, validate_current=CurrentWindowCheck.ALWAYS
            )
        self.assertFalse(outcome.ok)
        self.assertIsNone(outcome.frame)
        self.assertEqual(source.calls, 0)
        self.assertIn("客户区已变化", outcome.error or "")

    def test_client_geometry_change_during_capture_is_rejected(self) -> None:
        window = _window()
        moved = _window(client_rect=PixelRect(100, 100, 1280, 720))
        source = _CountingSource(Image.new("RGB", (1920, 1080), (3, 4, 5)))
        with mock.patch(
            "nte_auction.perception.capture.recheck_located_window",
            side_effect=[window, moved],
        ):
            outcome = capture_client(
                window, source=source, validate_current=CurrentWindowCheck.ALWAYS
            )
        self.assertFalse(outcome.ok)
        self.assertIn("客户区已变化", outcome.error or "")

    def test_lost_foreground_during_capture_is_rejected(self) -> None:
        window = _window()
        background = _window(foreground=False)
        source = _CountingSource(Image.new("RGB", (1920, 1080), (3, 4, 5)))
        with mock.patch(
            "nte_auction.perception.capture.recheck_located_window",
            side_effect=[window, background],
        ):
            outcome = capture_client(
                window, source=source, validate_current=CurrentWindowCheck.ALWAYS
            )
        self.assertFalse(outcome.ok)
        self.assertIn("不在前台", outcome.error or "")

    def test_injected_source_skips_live_recheck_by_default(self) -> None:
        window = _window()
        source = _CountingSource(Image.new("RGB", (1920, 1080), (3, 4, 5)))
        with mock.patch(
            "nte_auction.perception.capture.recheck_located_window"
        ) as recheck:
            outcome = capture_client(window, source=source)
        self.assertTrue(outcome.ok)
        recheck.assert_not_called()
        frame = outcome.frame
        if frame is None:
            self.fail("成功抓屏应带 frame")
        self.assertFalse(frame.quality.stable)

    def test_background_capture_records_rechecked_foreground_state(self) -> None:
        window = _window(foreground=False)
        now_foreground = _window(foreground=True)
        source = _CountingSource(Image.new("RGB", (1920, 1080), (3, 4, 5)))
        with mock.patch(
            "nte_auction.perception.capture.recheck_located_window",
            side_effect=[window, now_foreground, now_foreground],
        ):
            outcome = capture_client(
                window,
                require_foreground=False,
                source=source,
                validate_current=CurrentWindowCheck.ALWAYS,
            )
        self.assertTrue(outcome.ok)
        frame = outcome.frame
        if frame is None:
            self.fail("成功抓屏应带 frame")
        # 旧快照 foreground=False、抓屏后真实前台=True；质量位应写回 True。
        self.assertTrue(frame.quality.foreground)


class StabilityDiffTest(unittest.TestCase):
    def test_identical_frames_have_zero_difference(self) -> None:
        image = Image.new("RGB", (1920, 1080), (10, 20, 30))
        self.assertEqual(_mean_abs_difference(image, image.copy()), 0.0)

    def test_small_countdown_like_change_is_below_threshold(self) -> None:
        first = Image.new("RGB", (1920, 1080), (10, 20, 30))
        second = first.copy()
        for x in range(900, 1010):
            for y in range(55, 100):
                second.putpixel((x, y), (255, 255, 255))
        self.assertLess(_mean_abs_difference(first, second), 0.75)

    def test_large_scene_change_is_above_threshold(self) -> None:
        first = Image.new("RGB", (1920, 1080), (10, 20, 30))
        second = Image.new("RGB", (1920, 1080), (200, 180, 160))
        self.assertGreater(_mean_abs_difference(first, second), 0.75)


class _EmptyReader(OcrReader):
    def read_image(self, image: Image.Image) -> tuple[OcrToken, ...]:
        return ()

    def read_region(self, image: Image.Image, region: OcrRegion) -> str:
        return ""


def _capture_frame(image: Image.Image) -> Frame:
    return frame_from_image(
        image,
        frame_id=7,
        batch_id=8,
        quality=FrameQuality(
            window_ok=True,
            foreground=True,
            stable=False,
            source=FrameSource.SCREEN,
        ),
    )


class ObserveLiveStabilityTest(unittest.TestCase):
    def _run(self, second_image: Image.Image) -> ObservedCapture:
        window = _window()
        first: CaptureOutcome = CaptureOutcome.success(
            _capture_frame(Image.new("RGB", (1920, 1080), (10, 20, 30))),
            window=window,
        )
        second: CaptureOutcome = CaptureOutcome.success(
            _capture_frame(second_image),
            window=window,
        )
        with mock.patch(
            "nte_auction.perception.observe.find_game_window", return_value=window
        ), mock.patch(
            "nte_auction.perception.observe.capture_client",
            side_effect=[first, second],
        ) as captured:
            observed: ObservedCapture = observe_live(
                ReadOnlyInterpreter(ocr=_EmptyReader())
            )
        self.assertEqual(captured.call_count, 2)
        return observed

    def test_two_matching_frames_mark_stable(self) -> None:
        observed: ObservedCapture = self._run(
            Image.new("RGB", (1920, 1080), (10, 20, 30))
        )
        self.assertIsNotNone(observed.observation)
        if observed.observation is None:
            self.fail("稳定两帧应得到观察结果")
        self.assertTrue(observed.observation.frame.quality.stable)
        self.assertTrue(observed.capture.ok)

    def test_two_different_frames_remain_unstable(self) -> None:
        observed: ObservedCapture = self._run(
            Image.new("RGB", (1920, 1080), (200, 150, 100))
        )
        self.assertIsNotNone(observed.observation)
        if observed.observation is None:
            self.fail("不稳定时仍应返回观察结果但标记 stable=False")
        self.assertFalse(observed.observation.frame.quality.stable)
        self.assertTrue(any("stable=False" in note for note in observed.observation.frame.quality.notes))


if __name__ == "__main__":
    unittest.main()
