"""P4 感知层真实游戏截图回归（无仪器组主页、资产、出价金额、仪器清单）。

真实截图测试会真正调用 RapidOCR（约 4s/张），全部只读夹具，不改任何截图。
"""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

from PIL import Image

from nte_auction.adapter.perception import setup_observation_from_read
from nte_auction.domain.enums import InstrumentGroup, InstrumentId, PageKind, Venue
from nte_auction.domain.observations import SetupObservation
from nte_auction.models.bidding import AssistantRole
from nte_auction.perception import (
    BidAmountHudObservation,
    HomeOverlay,
    InstrumentPanelObservation,
    ReadOnlyInterpreter,
    RoundHudObservation,
    RoundOverlay,
    ScreenRead,
    SetupHudObservation,
    classify_round_overlay,
    read_bid_amount_hud,
    read_instrument_panel_hud,
)
from nte_auction.perception.ocr import OcrReader, OcrRegion, OcrToken, RapidOcrReader

FIXTURES_DIR: Path = Path(__file__).resolve().parent / "fixtures"
P4_DIR: Path = FIXTURES_DIR / "p4_extra"
NEW_SHOT_DIR: Path = FIXTURES_DIR / "new_shot"
NEW_SHOT_CROP: tuple[int, int, int, int] = (1, 31, 1921, 1111)

class _EmptyOcrReader(OcrReader):
    """所有区域都读不到的假读取器（验证全图 token 路径不依赖 rec-only）。"""

    def read_image(self, image: Image.Image) -> tuple[OcrToken, ...]:
        return ()

    def read_region(self, image: Image.Image, region: OcrRegion) -> str:
        return ""


# ---------------------------------------------------------------------------
# 真实截图回归（慢）
# ---------------------------------------------------------------------------


def _p4_image(name: str) -> Image.Image:
    path: Path = P4_DIR / name
    if not path.is_file():
        raise FileNotFoundError(f"找不到 P4 截图夹具：{path}")
    image: Image.Image = Image.open(path).convert("RGB")
    if image.size != (1920, 1080):
        raise ValueError(f"P4 截图 {name} 尺寸应为 1920×1080，实际 {image.size}")
    return image


def _new_shot_image(name: str) -> Image.Image:
    path: Path = NEW_SHOT_DIR / name
    if not path.is_file():
        raise FileNotFoundError(f"找不到新截图夹具：{path}")
    image: Image.Image = Image.open(path).convert("RGB")
    if image.size != (1922, 1112):
        raise ValueError(f"新截图 {name} 尺寸应为 1922×1112，实际 {image.size}")
    return image.crop(NEW_SHOT_CROP)


def _real_ocr_ready() -> bool:
    if importlib.util.find_spec("rapidocr") is None:
        return False
    return (P4_DIR / "拍卖主界面-无仪器组.png").is_file() and (
        NEW_SHOT_DIR / "拍卖主界面-仪器组内仪器被使用后-点击仪器栏后的界面.png"
    ).is_file()


REAL_OCR_READY: bool = _real_ocr_ready()
_INTERPRETER_HOLDER: list[ReadOnlyInterpreter | None] = [None]
_READ_CACHE: dict[str, ScreenRead] = {}


def _interpreter() -> ReadOnlyInterpreter:
    current: ReadOnlyInterpreter | None = _INTERPRETER_HOLDER[0]
    if current is None:
        fresh: ReadOnlyInterpreter = ReadOnlyInterpreter(RapidOcrReader())
        _INTERPRETER_HOLDER[0] = fresh
        return fresh
    return current


def _real_read_p4(name: str) -> ScreenRead:
    key: str = "p4/" + name
    cached: ScreenRead | None = _READ_CACHE.get(key)
    if cached is not None:
        return cached
    result: ScreenRead = _interpreter().interpret(_p4_image(name))
    _READ_CACHE[key] = result
    return result


def _real_read_new(name: str) -> ScreenRead:
    key: str = "new/" + name
    cached: ScreenRead | None = _READ_CACHE.get(key)
    if cached is not None:
        return cached
    result: ScreenRead = _interpreter().interpret(_new_shot_image(name))
    _READ_CACHE[key] = result
    return result


def _setup_of(read: ScreenRead) -> SetupHudObservation:
    hud: SetupHudObservation | None = read.setup_hud
    if hud is None:
        raise AssertionError(f"期望拍卖主页 HUD，实际 page={read.page.page}")
    return hud


def _round_of(read: ScreenRead) -> RoundHudObservation:
    hud: RoundHudObservation | None = read.round_hud
    if hud is None:
        raise AssertionError(f"期望回合页 HUD，实际 page={read.page.page}")
    return hud


def _panel_of(setup: SetupHudObservation) -> InstrumentPanelObservation:
    panel: InstrumentPanelObservation | None = setup.instrument_panel
    if panel is None:
        raise AssertionError(f"期望仪器面板观测，实际 overlay={setup.overlay}")
    return panel


@unittest.skipUnless(REAL_OCR_READY, "缺少 rapidocr 或 P4 真实截图夹具")
class RealP4FixtureTests(unittest.TestCase):
    def test_home_without_instrument_group_is_normal_state(self) -> None:
        read: ScreenRead = _real_read_p4("拍卖主界面-无仪器组.png")
        self.assertIs(read.page.page, PageKind.AUCTION_HOME)
        self.assertEqual(read.page.round_no, 0)
        self.assertIsNone(read.round_hud)
        self.assertIsNone(read.bid_amount_hud)
        setup: SetupHudObservation = _setup_of(read)
        self.assertIs(setup.overlay, HomeOverlay.NONE)
        self.assertIs(setup.venue, Venue.SEA_SHELL)
        self.assertIs(setup.assistant, AssistantRole.XIAOZHI)
        self.assertIsNone(setup.instrument_group)
        self.assertTrue(setup.instrument_group_absent_confirmed)
        self.assertIsNone(setup.instrument_panel)
        self.assertEqual(setup.assets, 221846547)
        self.assertEqual(setup.issues, ())
        self.assertEqual(read.issues, ())

    def test_instrument_panel_partial_use_general_advanced(self) -> None:
        name: str = "拍卖主界面-仪器组部分使用.png"
        read: ScreenRead = _real_read_p4(name)
        self.assertIs(read.page.page, PageKind.AUCTION_HOME)
        setup: SetupHudObservation = _setup_of(read)
        self.assertIs(setup.overlay, HomeOverlay.INSTRUMENT_GROUP)
        self.assertIs(setup.instrument_group, InstrumentGroup.GENERAL_ADVANCED)
        self.assertEqual(setup.assets, 221854249)
        self.assertTrue(any("5/6" in issue for issue in setup.issues))
        self.assertTrue(any("5/6" in issue for issue in read.issues))
        panel: InstrumentPanelObservation = _panel_of(setup)
        self.assertIs(panel.group, InstrumentGroup.GENERAL_ADVANCED)
        self.assertEqual(panel.group_text, "高级泛用仪器组")
        self.assertEqual(
            [row.instrument_id for row in panel.rows],
            [
                InstrumentId.LARGE_APPRAISAL,
                InstrumentId.LARGE_SIZE,
                InstrumentId.LARGE_IDENTIFY,
                InstrumentId.GOLD_TOTAL,
                InstrumentId.GOLD_CELLS,
            ],
        )
        self.assertEqual(
            [row.text for row in panel.rows],
            [
                "大型品鉴仪器",
                "大型尺寸仪器",
                "大型鉴定仪器",
                "金品估值仪器",
                "金品占格仪器",
            ],
        )
        self.assertEqual(
            [row.used for row in panel.rows], [True, False, False, False, False]
        )
        self.assertFalse(panel.complete)
        self.assertTrue(panel.can_refill)
        self.assertEqual(panel.available_instrument_ids, ())
        self.assertNotIn(
            InstrumentId.TWO_CELL_AVERAGE, [row.instrument_id for row in panel.rows]
        )
        self.assertTrue(any("5/6" in issue for issue in panel.issues))
        direct: InstrumentPanelObservation = read_instrument_panel_hud(
            _p4_image(name), read.tokens, _EmptyOcrReader()
        )
        self.assertEqual(direct, panel)

    def test_scrolled_group_list_does_not_trust_visible_top_row(self) -> None:
        # 真实夹具：列表已滚到底，顶部可见的是“高级品鉴仪器组”列表项，
        # 但右侧仍是初始预览的初级泛用；不能把顶部可见项当选中组。
        read: ScreenRead = _real_read_p4("拍卖主界面-仪器组弹层-底部.png")
        setup: SetupHudObservation = _setup_of(read)
        self.assertIs(setup.overlay, HomeOverlay.INSTRUMENT_GROUP)
        self.assertIsNone(setup.instrument_group)
        panel: InstrumentPanelObservation = _panel_of(setup)
        self.assertIsNone(panel.group)
        self.assertFalse(panel.complete)
        self.assertEqual(panel.available_instrument_ids, ())
        self.assertTrue(any("不能确认" in issue for issue in panel.issues))
        self.assertTrue(setup.issues)
        self.assertEqual(read.issues, setup.issues)

    def test_instrument_panel_preview_general_basic_now_supported(self) -> None:
        read: ScreenRead = _real_read_p4("拍卖主界面-仪器组弹层-顶部.png")
        setup: SetupHudObservation = _setup_of(read)
        self.assertIs(setup.overlay, HomeOverlay.INSTRUMENT_GROUP)
        self.assertIs(setup.instrument_group, InstrumentGroup.GENERAL_BASIC)
        self.assertFalse(setup.instrument_group_absent_confirmed)
        self.assertEqual(setup.assets, 221846547)
        self.assertEqual(setup.issues, ())
        panel: InstrumentPanelObservation = _panel_of(setup)
        self.assertIs(panel.group, InstrumentGroup.GENERAL_BASIC)
        self.assertEqual(panel.group_text, "初级泛用仪器组")
        self.assertEqual(
            [row.text for row in panel.rows],
            ["微型品鉴仪器", "微型尺寸仪器", "微型鉴定仪器"],
        )
        self.assertEqual(
            [row.instrument_id for row in panel.rows],
            list(InstrumentGroup.GENERAL_BASIC.instruments),
        )
        self.assertTrue(all(not row.used for row in panel.rows))
        self.assertTrue(panel.complete)
        self.assertFalse(panel.can_refill)
        self.assertEqual(
            panel.available_instrument_ids,
            InstrumentGroup.GENERAL_BASIC.instruments,
        )
        self.assertEqual(panel.issues, ())

    def test_instrument_panel_supreme_used_complete(self) -> None:
        name: str = "拍卖主界面-仪器组内仪器被使用后-点击仪器栏后的界面.png"
        read: ScreenRead = _real_read_new(name)
        self.assertIs(read.page.page, PageKind.AUCTION_HOME)
        setup: SetupHudObservation = _setup_of(read)
        self.assertIs(setup.overlay, HomeOverlay.INSTRUMENT_GROUP)
        self.assertIs(setup.instrument_group, InstrumentGroup.SUPREME)
        self.assertEqual(setup.assets, 227061331)
        self.assertEqual(setup.issues, ())
        panel: InstrumentPanelObservation = _panel_of(setup)
        self.assertIs(panel.group, InstrumentGroup.SUPREME)
        self.assertEqual(panel.group_text, "至尊仪器组")
        self.assertEqual(
            [row.instrument_id for row in panel.rows],
            list(InstrumentGroup.SUPREME.instruments),
        )
        self.assertEqual(
            [row.used for row in panel.rows], [False, True, False, True, False]
        )
        text_by_id: dict[InstrumentId, str] = {
            row.instrument_id: row.text
            for row in panel.rows
            if row.instrument_id is not None
        }
        self.assertEqual(text_by_id[InstrumentId.SUPER_APPRAISAL], "超级品鉴仪器")
        self.assertEqual(text_by_id[InstrumentId.SUPER_IDENTIFY], "超级鉴定仪器")
        self.assertTrue(panel.complete)
        self.assertTrue(panel.can_refill)
        self.assertEqual(panel.issues, ())
        self.assertEqual(
            panel.available_instrument_ids,
            (
                InstrumentId.SUPREME_IDENTIFY,
                InstrumentId.SUPER_SIZE,
                InstrumentId.NINE_CELL_AVERAGE,
            ),
        )
        direct: InstrumentPanelObservation = read_instrument_panel_hud(
            _new_shot_image(name), read.tokens, _EmptyOcrReader()
        )
        self.assertEqual(direct, panel)

    def test_instrument_panel_unused_old_fixture_now_complete_basic(self) -> None:
        read: ScreenRead = _real_read_new("拍卖主界面-仪器组未使用时点击仪器栏.png")
        setup: SetupHudObservation = _setup_of(read)
        self.assertIs(setup.overlay, HomeOverlay.INSTRUMENT_GROUP)
        self.assertIs(setup.instrument_group, InstrumentGroup.GENERAL_BASIC)
        self.assertEqual(setup.assets, 228251331)
        panel: InstrumentPanelObservation = _panel_of(setup)
        self.assertIs(panel.group, InstrumentGroup.GENERAL_BASIC)
        self.assertTrue(panel.complete)
        self.assertFalse(panel.can_refill)
        self.assertEqual(
            panel.available_instrument_ids,
            InstrumentGroup.GENERAL_BASIC.instruments,
        )
        self.assertEqual(len(panel.rows), 3)
        self.assertEqual(
            [row.instrument_id for row in panel.rows],
            list(InstrumentGroup.GENERAL_BASIC.instruments),
        )

    def test_confirm_overlays_unchanged(self) -> None:
        refill: ScreenRead = _real_read_p4("拍卖主界面-一键补全确认.png")
        self.assertIs(refill.page.page, PageKind.AUCTION_HOME)
        self.assertIsNone(refill.bid_amount_hud)
        refill_hud: SetupHudObservation = _setup_of(refill)
        self.assertIs(refill_hud.overlay, HomeOverlay.REFILL_CONFIRM)
        self.assertIsNone(refill_hud.venue)
        self.assertIs(refill_hud.assistant, AssistantRole.UNKNOWN)
        self.assertIsNone(refill_hud.instrument_group)
        self.assertEqual(refill_hud.assets, 0)
        self.assertEqual(refill_hud.issues, ())
        self.assertFalse(refill_hud.instrument_group_absent_confirmed)
        self.assertIsNone(refill_hud.instrument_panel)

        start: ScreenRead = _real_read_new("拍卖主界面-开始匹配.png")
        self.assertIs(start.page.page, PageKind.AUCTION_HOME)
        self.assertIsNone(start.bid_amount_hud)
        start_hud: SetupHudObservation = _setup_of(start)
        self.assertIs(start_hud.overlay, HomeOverlay.START_CONFIRM)
        self.assertIsNone(start_hud.venue)
        self.assertIs(start_hud.assistant, AssistantRole.UNKNOWN)
        self.assertIsNone(start_hud.instrument_group)
        self.assertEqual(start_hud.assets, 0)
        self.assertEqual(start_hud.issues, ())
        self.assertFalse(start_hud.instrument_group_absent_confirmed)
        self.assertIsNone(start_hud.instrument_panel)

    def test_instrument_list_overlay(self) -> None:
        read: ScreenRead = _real_read_p4("拍卖局内-仪器列表.png")
        self.assertIs(read.page.page, PageKind.AUCTION_ROUND)
        self.assertEqual(read.page.round_no, 1)
        self.assertIs(read.page.page, PageKind.AUCTION_ROUND)
        round_hud: RoundHudObservation = _round_of(read)
        self.assertEqual(round_hud.round_no, 1)
        self.assertIs(round_hud.overlay, RoundOverlay.INSTRUMENT_LIST)
        self.assertIs(classify_round_overlay(read.tokens), RoundOverlay.INSTRUMENT_LIST)
        self.assertIsNone(read.bid_amount_hud)
        self.assertIsNone(read.setup_hud)

    def test_bid_amount_entered_123456(self) -> None:
        name: str = "拍卖局内-出价面板-已输入123456.png"
        read: ScreenRead = _real_read_p4(name)
        self.assertIs(read.page.page, PageKind.AUCTION_ROUND)
        self.assertEqual(read.page.round_no, 1)
        round_hud: RoundHudObservation = _round_of(read)
        self.assertIs(round_hud.overlay, RoundOverlay.BID_ENTRY)
        obs: BidAmountHudObservation | None = read.bid_amount_hud
        self.assertIsNotNone(obs)
        if obs is None:
            return
        self.assertIs(obs.page, PageKind.AUCTION_ROUND)
        self.assertEqual(obs.round_no, 1)
        self.assertEqual(obs.amount, 123456)
        self.assertTrue(obs.read_ok)
        self.assertFalse(obs.empty)
        self.assertEqual(obs.issues, ())
        # 绿色缩写（123.46K→123460）、推荐出价（150,000）、可输入范围上限都不是金额。
        self.assertNotEqual(obs.amount, 123460)
        self.assertNotEqual(obs.amount, 150000)
        self.assertNotEqual(obs.amount, 221854249)
        direct: BidAmountHudObservation = read_bid_amount_hud(
            _p4_image(name), read.tokens, _EmptyOcrReader()
        )
        self.assertEqual(direct, obs)

    def test_bid_amount_open_and_cleared_are_legal_empty_inputs(self) -> None:
        for name in ("拍卖局内-出价面板-打开.png", "拍卖局内-出价面板-已清空.png"):
            with self.subTest(name=name):
                read: ScreenRead = _real_read_p4(name)
                self.assertIs(read.page.page, PageKind.AUCTION_ROUND)
                round_hud: RoundHudObservation = _round_of(read)
                self.assertIs(round_hud.overlay, RoundOverlay.BID_ENTRY)
                obs: BidAmountHudObservation | None = read.bid_amount_hud
                self.assertIsNotNone(obs)
                if obs is None:
                    continue
                self.assertIs(obs.page, PageKind.AUCTION_ROUND)
                self.assertEqual(obs.round_no, 1)
                self.assertEqual(obs.amount, 0)
                self.assertTrue(obs.read_ok)
                self.assertTrue(obs.empty)
                self.assertEqual(obs.issues, ())
                direct: BidAmountHudObservation = read_bid_amount_hud(
                    _p4_image(name), read.tokens, _EmptyOcrReader()
                )
                self.assertEqual(direct, obs)


@unittest.skipUnless(REAL_OCR_READY, "缺少 rapidocr 或 P4 真实截图夹具")
class RealSetupAdaptationTests(unittest.TestCase):
    def test_real_home_without_group_maps_to_domain_observation(self) -> None:
        read: ScreenRead = _real_read_p4("拍卖主界面-无仪器组.png")
        result: SetupObservation = setup_observation_from_read(
            read, available_instrument_ids=()
        )
        self.assertIs(result.venue, Venue.SEA_SHELL)
        self.assertIs(result.assistant, AssistantRole.XIAOZHI)
        self.assertIsNone(result.instrument_group)
        self.assertEqual(result.available_instrument_ids, ())
        self.assertEqual(result.assets, 221_846_547)


if __name__ == "__main__":
    unittest.main()
