"""P7 快速探针测试：固定区域 rec-only OCR 的页面/金额识别与 GameEye 快速路径。"""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

from nte_auction.agent.layout import GridScrollTarget
from nte_auction.app.live_context import LiveRoundContext
from nte_auction.app.live_eye import GameEye
from nte_auction.automation.time_budget import SystemClock
from nte_auction.domain.actions import InputReceipt
from nte_auction.domain.enums import (
    ActionKind,
    DispatchStatus,
    InstrumentGroup,
    PageKind,
)
from nte_auction.domain.observations import PageObservation
from nte_auction.perception.frame import (
    Frame,
    FrameQuality,
    FrameSource,
    FrameTransform,
    PixelPoint,
    PixelRect,
    PixelSize,
)
from nte_auction.perception.ocr import RapidOcrReader
from nte_auction.perception.quick_probe import (
    quick_bid_amount,
    quick_bid_hud,
    quick_page_observation,
)
from tests.test_perception_grid import _load_new_page, NEW_TOP, SETTLE_TOP

FIXTURES: Path = Path(__file__).resolve().parent / "fixtures"


def _frame(image: Image.Image, *, quality: FrameQuality | None = None) -> Frame:
    transform = FrameTransform(
        source_size=PixelSize(1920, 1080),
        content_rect=PixelRect(0, 0, 1920, 1080),
        view_rect=PixelRect(0, 0, 1920, 1080),
        scale=1.0,
        client_origin=PixelPoint(0, 0),
    )
    return Frame(
        frame_id=1,
        batch_id=1,
        captured_at=datetime(2026, 12, 20, tzinfo=timezone.utc),
        image=image,
        transform=transform,
        quality=quality
        if quality is not None
        else FrameQuality(
            window_ok=True,
            foreground=True,
            stable=True,
            source=FrameSource.FILE,
        ),
    )


def _image(relative: str) -> Image.Image:
    with Image.open(FIXTURES / relative) as raw:
        image = raw.convert("RGB")
    if image.size != (1920, 1080):
        image = image.crop((1, 31, 1921, 1111))
    return image


class QuickProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ocr = RapidOcrReader()
        # 预热：首次加载 ONNX 约 2~3s；之后区域 rec-only 才是毫秒级。
        cls.ocr.read_image(Image.new("RGB", (640, 160), (255, 255, 255)))
        cls.round_frame = _frame(_load_new_page(NEW_TOP))
        cls.settle_frame = _frame(_load_new_page(SETTLE_TOP))
        cls.home_frame = _frame(_image("p4_extra/拍卖主界面-已装备高级泛用.png"))
        cls.bid_frame = _frame(_image("p4_extra/拍卖局内-出价面板-已输入123456.png"))
        cls.round_no_overlay = _frame(
            _image("new_shot/拍卖局内-4楼退出-出价为0.png")
        )
        cls.settle_anim = _frame(_image("p4_extra/拍卖结算-动画中.png"))

    def test_quick_page_round_fixture(self) -> None:
        page = quick_page_observation(self.round_frame, self.ocr)
        self.assertIsNotNone(page)
        if page is not None:
            self.assertIs(page.page, PageKind.AUCTION_ROUND)
            self.assertEqual(page.round_no, 1)
            self.assertTrue(page.is_trustworthy)

    def test_quick_page_settlement_fixture(self) -> None:
        page = quick_page_observation(self.settle_frame, self.ocr)
        self.assertIsNotNone(page)
        if page is not None:
            self.assertIs(page.page, PageKind.AUCTION_SETTLEMENT)
            self.assertEqual(page.round_no, 0)
        animating = quick_page_observation(self.settle_anim, self.ocr)
        self.assertIsNotNone(animating)
        if animating is not None:
            self.assertIs(animating.page, PageKind.AUCTION_SETTLEMENT)

    def test_quick_page_home_fixture(self) -> None:
        page = quick_page_observation(self.home_frame, self.ocr)
        self.assertIsNotNone(page)
        if page is not None:
            self.assertIs(page.page, PageKind.AUCTION_HOME)

    def test_quick_page_unknown_and_untrusted_return_none(self) -> None:
        blank = _frame(Image.new("RGB", (1920, 1080), (255, 255, 255)))
        self.assertIsNone(quick_page_observation(blank, self.ocr))
        untrusted = replace(
            self.round_frame,
            quality=replace(self.round_frame.quality, foreground=False),
        )
        self.assertIsNone(quick_page_observation(untrusted, self.ocr))
        self.assertIsNone(quick_bid_amount(untrusted, self.ocr))

    def test_quick_bid_amount_on_bid_panel_fixture(self) -> None:
        amount = quick_bid_amount(self.bid_frame, self.ocr)
        self.assertIsNotNone(amount)
        if amount is not None:
            self.assertEqual(amount.amount, 123456)
            self.assertIs(amount.page, PageKind.AUCTION_ROUND)
            self.assertTrue(amount.is_trustworthy)
        hud = quick_bid_hud(self.bid_frame, self.ocr)
        self.assertIsNotNone(hud)
        if hud is not None:
            self.assertEqual(hud.amount, 123456)
            self.assertTrue(hud.read_ok)
            self.assertFalse(hud.empty)

    def test_quick_bid_amount_requires_bid_overlay(self) -> None:
        self.assertIsNone(quick_bid_amount(self.round_no_overlay, self.ocr))
        self.assertIsNone(quick_bid_amount(self.home_frame, self.ocr))
        self.assertIsNone(quick_bid_hud(self.round_frame, self.ocr))


class _FastObserver:
    """只实现 GameEye 快速路径所需的最小替身。"""

    last_error: str | None = None

    def __init__(self) -> None:
        self.probe_calls = 0
        self.observe_calls = 0
        self.capture_calls = 0
        self.bid_value = None

    def probe_page(self, *, frame_id: int, batch_id: int) -> PageObservation:
        self.probe_calls += 1
        return PageObservation(
            page=PageKind.AUCTION_ROUND, round_no=2, stable=True, foreground=True, window_ok=True
        )

    def probe_bid_amount(self, *, frame_id: int, batch_id: int):
        return self.bid_value

    def observe(self, *, frame_id: int, batch_id: int):
        self.observe_calls += 1
        return None

    def capture_stable(self, *, frame_id: int, batch_id: int):
        self.capture_calls += 1
        return None


class _NullHand:
    def scroll_grid(self, attempt_id: str, target: GridScrollTarget) -> InputReceipt:
        raise AssertionError("快速页面路径不应发输入")

    def open_instrument_panel(self, attempt_id: str) -> InputReceipt:
        raise AssertionError

    def preview_instrument_group(
        self, attempt_id: str, group: InstrumentGroup
    ) -> InputReceipt:
        raise AssertionError

    def scroll_instrument_panel(self, attempt_id: str, notches: int) -> InputReceipt:
        raise AssertionError

    def close_instrument_panel(self, attempt_id: str) -> InputReceipt:
        raise AssertionError

    def skip_settlement_animation(self, attempt_id: str) -> InputReceipt:
        raise AssertionError


class GameEyeFastPathTests(unittest.TestCase):
    def test_sample_page_uses_quick_probe_and_caches_shortly(self) -> None:
        observer = _FastObserver()
        eye = GameEye(
            hand=_NullHand(),
            clock=SystemClock(),
            expected_group=InstrumentGroup.GENERAL_ADVANCED,
            context=LiveRoundContext(),
            observer=observer,
        )
        page = eye.sample_page()
        self.assertIs(page.page, PageKind.AUCTION_ROUND)
        self.assertEqual(page.round_no, 2)
        self.assertEqual(observer.probe_calls, 1)
        self.assertEqual(observer.observe_calls, 0)
        eye.sample_page()
        self.assertEqual(observer.probe_calls, 1)
        self.assertEqual(observer.observe_calls, 0)

    def test_read_bid_amount_uses_quick_probe_when_available(self) -> None:
        from nte_auction.domain.observations import BidAmountObservation

        observer = _FastObserver()
        observer.bid_value = BidAmountObservation(
            page=PageKind.AUCTION_ROUND,
            round_no=2,
            amount=693745,
            stable=True,
            foreground=True,
            window_ok=True,
        )
        eye = GameEye(
            hand=_NullHand(),
            clock=SystemClock(),
            expected_group=InstrumentGroup.GENERAL_ADVANCED,
            context=LiveRoundContext(),
            observer=observer,
        )
        amount = eye.read_bid_amount()
        self.assertIsNotNone(amount)
        if amount is not None:
            self.assertEqual(amount.amount, 693745)
        self.assertEqual(observer.observe_calls, 0)


if __name__ == "__main__":
    unittest.main()
