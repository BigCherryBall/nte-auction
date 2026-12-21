"""P3 感知层 HUD/OCR 真实截图回归测试。

真实截图测试会真正调用 RapidOCR（首次约 4s/张），整套约 1 分钟。
测试只读 fixtures，不读取 data/，不修改任何截图。
"""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

from PIL import Image

from nte_auction.domain.enums import BoxType, InstrumentGroup, PageKind, Venue
from nte_auction.models.bidding import AssistantRole
from nte_auction.models.catalog import Quality
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.valuation.contracts import TierAvg, TierCells, TierCount
from nte_auction.perception import hud as hud_module
from nte_auction.perception.hud import (
    ReadOnlyInterpreter,
    ReportHudObservation,
    ScreenRead,
    SettlementHudObservation,
    SetupHudObservation,
    read_setup_hud,
)
from nte_auction.perception.ocr import OcrReader, OcrRegion, OcrToken
from nte_auction.perception.observations import (
    RevealedBid,
    RevealedBidKind,
    RoundDisplayMode,
    RoundHudObservation,
)
from nte_auction.perception.page import HomeOverlay, RoundOverlay

FIXTURES_DIR: Path = Path(__file__).resolve().parent / "fixtures"
NEW_SHOT_DIR: Path = FIXTURES_DIR / "new_shot"
OLD_SHOT_DIR: Path = FIXTURES_DIR / "screenshots" / "真实全屏截图"
NEW_SHOT_CROP: tuple[int, int, int, int] = (1, 31, 1921, 1111)


# ---------------------------------------------------------------------------
# 通用构造器
# ---------------------------------------------------------------------------


def token(
    text: str,
    x: int = 0,
    y: int = 0,
    *,
    width: int = 0,
    height: int = 24,
    confidence: float = 0.99,
) -> OcrToken:
    actual_width: int = width if width > 0 else max(20, len(text) * 22)
    return OcrToken(
        text=text,
        confidence=confidence,
        x0=x,
        y0=y,
        x1=x + actual_width,
        y1=y + height,
    )


def page_tokens(*texts: str) -> tuple[OcrToken, ...]:
    built: list[OcrToken] = []
    for index, text in enumerate(texts):
        built.append(token(text, x=10, y=index * 44, height=28))
    return tuple(built)


# ---------------------------------------------------------------------------
# 假 OCR（测试用）
# ---------------------------------------------------------------------------


class _RegionMapOcrReader(OcrReader):
    """按 OcrRegion 精确返回预设文本的假读取器（用于文本构造用例）。"""

    regions: dict[OcrRegion, str]

    def __init__(self, regions: dict[OcrRegion, str]) -> None:
        self.regions = regions

    def read_image(self, image: Image.Image) -> tuple[OcrToken, ...]:
        return ()

    def read_region(self, image: Image.Image, region: OcrRegion) -> str:
        return self.regions.get(region, "")


class _EmptyOcrReader(OcrReader):
    """所有区域都读不到文字的假读取器（验证全图 token 兜底）。"""

    def read_image(self, image: Image.Image) -> tuple[OcrToken, ...]:
        return ()

    def read_region(self, image: Image.Image, region: OcrRegion) -> str:
        return ""


# ---------------------------------------------------------------------------
# 真实截图回归（慢）
# ---------------------------------------------------------------------------


def _new(name: str) -> Image.Image:
    image: Image.Image = Image.open(NEW_SHOT_DIR / name).convert("RGB")
    return image.crop(NEW_SHOT_CROP)


def _old(name: str) -> Image.Image:
    image: Image.Image = Image.open(OLD_SHOT_DIR / name).convert("RGB")
    return image.resize((1920, 1080), Image.Resampling.LANCZOS)


def _real_ocr_ready() -> bool:
    if importlib.util.find_spec("rapidocr") is None:
        return False
    return (NEW_SHOT_DIR / "拍卖主界面.png").is_file() and (
        OLD_SHOT_DIR / "对局2-第二回合.png"
    ).is_file()


REAL_OCR_READY: bool = _real_ocr_ready()
_INTERPRETER_HOLDER: list[ReadOnlyInterpreter | None] = [None]
_READ_CACHE: dict[str, ScreenRead] = {}


def _interpreter() -> ReadOnlyInterpreter:
    current: ReadOnlyInterpreter | None = _INTERPRETER_HOLDER[0]
    if current is None:
        fresh: ReadOnlyInterpreter = ReadOnlyInterpreter()
        _INTERPRETER_HOLDER[0] = fresh
        return fresh
    return current


def read_new(name: str) -> ScreenRead:
    key: str = "new/" + name
    cached: ScreenRead | None = _READ_CACHE.get(key)
    if cached is not None:
        return cached
    result: ScreenRead = _interpreter().interpret(_new(name))
    _READ_CACHE[key] = result
    return result


def read_old(name: str) -> ScreenRead:
    key: str = "old/" + name
    cached: ScreenRead | None = _READ_CACHE.get(key)
    if cached is not None:
        return cached
    result: ScreenRead = _interpreter().interpret(_old(name))
    _READ_CACHE[key] = result
    return result


def _round(read: ScreenRead) -> RoundHudObservation:
    hud: RoundHudObservation | None = read.round_hud
    if hud is None:
        raise AssertionError(f"期望回合页 HUD，实际 page={read.page.page}")
    return hud


def _setup(read: ScreenRead) -> SetupHudObservation:
    hud: SetupHudObservation | None = read.setup_hud
    if hud is None:
        raise AssertionError(f"期望拍卖主页 HUD，实际 page={read.page.page}")
    return hud


@unittest.skipUnless(REAL_OCR_READY, "缺少 rapidocr 或真实截图夹具")
class RealScreenshotTests(unittest.TestCase):
    def test_home(self) -> None:
        read: ScreenRead = read_new("拍卖主界面.png")
        self.assertIs(read.page.page, PageKind.AUCTION_HOME)
        self.assertEqual(read.page.round_no, 0)
        self.assertGreaterEqual(read.page.confidence, 0.9)
        self.assertIsNone(read.round_hud)
        self.assertIsNone(read.settlement_hud)
        self.assertIsNone(read.report_hud)
        hud: SetupHudObservation = _setup(read)
        self.assertIs(hud.overlay, HomeOverlay.NONE)
        self.assertIs(hud.venue, Venue.PEARL)
        self.assertIs(hud.assistant, AssistantRole.XIAOZHI)
        self.assertIs(hud.instrument_group, InstrumentGroup.SUPREME)
        self.assertEqual(hud.assets, 228251331)
        self.assertEqual(hud.issues, ())

    def test_round_one_normal_dark(self) -> None:
        read: ScreenRead = read_new("网格-顶.png")
        self.assertIs(read.page.page, PageKind.AUCTION_ROUND)
        self.assertEqual(read.page.round_no, 1)
        hud: RoundHudObservation = _round(read)
        self.assertEqual(hud.round_no, 1)
        self.assertIs(hud.buff, FieldBuff.DARK)
        self.assertIs(hud.box, BoxType.PEARL_FINE)
        self.assertIs(hud.venue, Venue.PEARL)
        self.assertEqual(hud.system_estimate, 165996)
        self.assertEqual(hud.assets, 226832910)
        self.assertEqual(hud.countdown_seconds, 31)
        self.assertIs(hud.display_mode, RoundDisplayMode.NORMAL)
        self.assertTrue(hud.history_complete)
        self.assertIs(hud.overlay, RoundOverlay.NONE)
        self.assertEqual(hud.infos, ())
        self.assertEqual(hud.revealed_bids, (None, None, None, None))
        names: list[str] = [player.name for player in hud.players]
        self.assertEqual(names[:3], ["爱愿妖精", "614", "黑岩"])
        # 截图里名牌文字本身就到「版」为止（4x 放大也无右括号）；保留原全角「（」，
        # 不凭空补一个「）」。见最终汇报的 OCR 限制说明。
        self.assertEqual(names[3], "良子（研升专版")
        self.assertEqual([player.is_myself for player in hud.players], [True, False, False, False])
        self.assertEqual([player.has_exited for player in hud.players], [False, False, False, False])
        for player in hud.players:
            self.assertEqual(player.bidding_history, (0, 0, 0, 0, 0, 0))
            self.assertEqual(player.instrument_history, (0, 0, 0, 0, 0, 0))
            self.assertIs(player.assistant, AssistantRole.UNKNOWN)
        self.assertIs(hud.assistant, AssistantRole.UNKNOWN)

    def test_round_three_fourth_exited(self) -> None:
        read: ScreenRead = read_new("拍卖局内-4楼退出-出价为0.png")
        self.assertIs(read.page.page, PageKind.AUCTION_ROUND)
        self.assertEqual(read.page.round_no, 3)
        hud: RoundHudObservation = _round(read)
        self.assertEqual(hud.round_no, 3)
        self.assertIs(hud.buff, FieldBuff.SHINING_HEART)
        self.assertIs(hud.box, BoxType.PEARL_BRIGHT)
        self.assertIs(hud.venue, Venue.PEARL)
        self.assertEqual(hud.system_estimate, 1329929)
        self.assertEqual(hud.assets, 226981331)
        self.assertEqual(hud.countdown_seconds, 44)
        self.assertIs(hud.display_mode, RoundDisplayMode.NORMAL)
        self.assertTrue(hud.history_complete)
        self.assertEqual(hud.infos, ())
        self.assertEqual(
            [player.name for player in hud.players],
            ["爱愿妖精", "入", "再睡一觉", "愿卿顺遂无忧"],
        )
        self.assertEqual(
            [player.is_myself for player in hud.players],
            [True, False, False, False],
        )
        self.assertEqual(
            [player.bidding_history for player in hud.players],
            [
                (1390000, 1440000, 0, 0, 0, 0),
                (889000, 2280000, 0, 0, 0, 0),
                (2000000, 2600000, 0, 0, 0, 0),
                (1300000, 0, 0, 0, 0, 0),
            ],
        )
        self.assertEqual(
            [player.has_exited for player in hud.players],
            [False, False, False, True],
        )
        self.assertEqual(hud.revealed_bids, (None, None, None, None))
        self.assertTrue(all("assistant" in issue for issue in hud.issues))

    def test_reveal_amounts_complete(self) -> None:
        read: ScreenRead = read_new("拍卖局内-出价完全展示.png")
        self.assertIs(read.page.page, PageKind.AUCTION_ROUND)
        self.assertEqual(read.page.round_no, 2)
        hud: RoundHudObservation = _round(read)
        self.assertIs(hud.display_mode, RoundDisplayMode.BID_REVEAL_COMPLETE)
        self.assertFalse(hud.history_complete)
        self.assertIs(hud.buff, FieldBuff.STANDARD)
        self.assertIs(hud.box, BoxType.PEARL_QUIRKY)
        self.assertEqual(hud.system_estimate, 94778)
        self.assertEqual(hud.assets, 228231331)
        self.assertEqual(hud.countdown_seconds, 24)
        self.assertEqual(
            [player.name for player in hud.players],
            ["donk666", "陌恋天", "爱愿妖精", "凉宫"],
        )
        self.assertEqual(
            [player.is_myself for player in hud.players],
            [False, False, True, False],
        )
        for player in hud.players:
            self.assertEqual(player.bidding_history, (0, 0, 0, 0, 0, 0))
        self.assertEqual(
            [player.has_exited for player in hud.players],
            [False, False, False, True],
        )
        bids: list[RevealedBid | None] = list(hud.revealed_bids)
        self.assertEqual(
            [None if bid is None else bid.amount for bid in bids],
            [888888, 320000, 890000, 0],
        )
        self.assertTrue(all(bid is not None and bid.kind is RevealedBidKind.AMOUNT for bid in bids))
        self.assertEqual(
            hud.infos,
            (TierCount(quality=Quality.PURPLE, n=8, is_public=True),),
        )
        self.assertEqual(hud.issues, ("assistant: 局内画面未提供可映射的官方角色名（置 UNKNOWN）",))

    def test_reveal_ranks_complete_dark(self) -> None:
        read: ScreenRead = read_new("天黑了-名次完全展示.png")
        self.assertIs(read.page.page, PageKind.AUCTION_ROUND)
        self.assertEqual(read.page.round_no, 1)
        hud: RoundHudObservation = _round(read)
        self.assertIs(hud.buff, FieldBuff.DARK)
        self.assertIs(hud.display_mode, RoundDisplayMode.BID_REVEAL_COMPLETE)
        self.assertFalse(hud.history_complete)
        self.assertIs(hud.box, BoxType.PEARL_BRIGHT)
        self.assertEqual(hud.system_estimate, 750401)
        self.assertEqual(hud.assets, 221292062)
        self.assertEqual(hud.countdown_seconds, 24)
        self.assertEqual(
            [player.name for player in hud.players],
            ["爱愿妖精", "欸、", "218022109070#39", "但为君故"],
        )
        self.assertEqual([player.is_myself for player in hud.players], [True, False, False, False])
        self.assertEqual([player.has_exited for player in hud.players], [False, False, False, False])
        self.assertEqual(
            [None if bid is None else bid.rank for bid in hud.revealed_bids],
            [1, 4, 2, 3],
        )
        for bid in hud.revealed_bids:
            self.assertIsNotNone(bid)
            if bid is not None:
                self.assertIs(bid.kind, RevealedBidKind.RANK)
        self.assertEqual(hud.infos, ())

    def test_reveal_amounts_partial_is_not_complete(self) -> None:
        read: ScreenRead = read_new("拍卖局内-出价展示中.png")
        self.assertIs(read.page.page, PageKind.AUCTION_ROUND)
        self.assertEqual(read.page.round_no, 3)
        hud: RoundHudObservation = _round(read)
        self.assertIs(hud.display_mode, RoundDisplayMode.BID_REVEAL_PARTIAL)
        self.assertFalse(hud.history_complete)
        self.assertEqual(hud.system_estimate, 289646)
        self.assertEqual(hud.assets, 227021331)
        self.assertEqual(hud.countdown_seconds, 25)
        self.assertIs(hud.buff, FieldBuff.STANDARD)
        self.assertIs(hud.box, BoxType.PEARL_COMPLETE)
        self.assertEqual(
            [None if bid is None else bid.amount for bid in hud.revealed_bids],
            [1350000, 590000, None, None],
        )
        self.assertEqual(
            [player.is_myself for player in hud.players],
            [False, True, False, False],
        )
        for player in hud.players:
            self.assertEqual(player.bidding_history, (0, 0, 0, 0, 0, 0))
        self.assertEqual(
            hud.infos,
            (TierCount(quality=Quality.BLUE, n=3, is_public=True),),
        )
        self.assertTrue(any("2/4" in issue for issue in hud.issues))

    def test_reveal_ranks_partial_is_not_complete(self) -> None:
        read: ScreenRead = read_new("天黑了-名次展示中.png")
        self.assertIs(read.page.page, PageKind.AUCTION_ROUND)
        self.assertEqual(read.page.round_no, 3)
        hud: RoundHudObservation = _round(read)
        self.assertIs(hud.display_mode, RoundDisplayMode.BID_REVEAL_PARTIAL)
        self.assertFalse(hud.history_complete)
        self.assertIs(hud.buff, FieldBuff.DARK)
        self.assertEqual(hud.system_estimate, 1078623)
        self.assertEqual(hud.assets, 221314157)
        self.assertEqual(hud.countdown_seconds, 25)
        self.assertEqual(
            [player.name for player in hud.players],
            ["爱愿妖精", "欸、", "218022109070#39", "但为君故"],
        )
        self.assertEqual(
            [None if bid is None else bid.rank for bid in hud.revealed_bids],
            [3, 4, 2, None],
        )
        for player in hud.players:
            self.assertEqual(player.bidding_history, (0, 0, 0, 0, 0, 0))
        self.assertEqual(
            hud.infos,
            (TierCells(quality=Quality.BLUE, n=23, is_public=True),),
        )
        self.assertTrue(any("3/4" in issue for issue in hud.issues))

    def test_report_rows_and_zero_level(self) -> None:
        read: ScreenRead = read_new("拍卖局内-举报界面-退出的路人等级为0.png")
        self.assertIs(read.page.page, PageKind.REPORT)
        self.assertIsNone(read.round_hud)
        hud: ReportHudObservation | None = read.report_hud
        self.assertIsNotNone(hud)
        if hud is None:
            return
        self.assertEqual(len(hud.rows), 3)
        self.assertEqual(
            [(row.uid, row.name, row.level, row.level_read_ok) for row in hud.rows],
            [
                ("216003401031", "入", 59, True),
                ("215029475034", "再睡一觉", 59, True),
                ("215087316011", "愿卿顺遂无忧", 0, True),
            ],
        )
        self.assertEqual(hud.issues, ())
        self.assertEqual(read.issues, ())

    def test_settlement_self_won_zero_bonus(self) -> None:
        read: ScreenRead = read_new("拍卖结算-我拿下.png")
        self.assertIs(read.page.page, PageKind.AUCTION_SETTLEMENT)
        hud: SettlementHudObservation | None = read.settlement_hud
        self.assertIsNotNone(hud)
        if hud is None:
            return
        self.assertEqual(hud.winner_name, "爱愿妖精")
        self.assertEqual(hud.deal_price, 1170000)
        self.assertEqual(hud.actual_value, 628180)
        self.assertEqual(hud.profit_loss, -541820)
        self.assertEqual(hud.bonus, 0)
        self.assertEqual(hud.system_estimate, 628180)
        self.assertEqual(hud.assets, 227061331)
        self.assertIs(hud.assistant, AssistantRole.XIAOZHI)
        self.assertEqual(hud.issues, ())

    def test_settlement_other_won_bonus(self) -> None:
        read: ScreenRead = read_new("拍卖结算-别人拿下.png")
        self.assertIs(read.page.page, PageKind.AUCTION_SETTLEMENT)
        hud: SettlementHudObservation | None = read.settlement_hud
        self.assertIsNotNone(hud)
        if hud is None:
            return
        self.assertEqual(hud.winner_name, "入")
        self.assertEqual(hud.deal_price, 2888888)
        self.assertEqual(hud.actual_value, 1773092)
        self.assertEqual(hud.profit_loss, -1115796)
        self.assertEqual(hud.bonus, 111579)
        self.assertEqual(hud.system_estimate, 1773092)
        self.assertEqual(hud.assets, 227092910)
        self.assertIs(hud.assistant, AssistantRole.XIAOZHI)
        self.assertEqual(hud.issues, ())

    def test_settlement_grid_top(self) -> None:
        read: ScreenRead = read_new("结算-网格-顶.png")
        self.assertIs(read.page.page, PageKind.AUCTION_SETTLEMENT)
        hud: SettlementHudObservation | None = read.settlement_hud
        self.assertIsNotNone(hud)
        if hud is None:
            return
        self.assertEqual(hud.winner_name, "爱愿妖精")
        self.assertEqual(hud.deal_price, 5200000)
        self.assertEqual(hud.actual_value, 12984511)
        self.assertEqual(hud.profit_loss, 7784511)
        self.assertEqual(hud.bonus, 0)
        self.assertEqual(hud.system_estimate, 12984511)
        self.assertEqual(hud.assets, 221452910)
        self.assertIs(hud.assistant, AssistantRole.XIAOZHI)
        self.assertEqual(hud.issues, ())

    def test_game_main_world(self) -> None:
        read: ScreenRead = read_new("大世界.png")
        self.assertIs(read.page.page, PageKind.GAME_MAIN)
        self.assertIsNone(read.round_hud)
        self.assertIsNone(read.setup_hud)
        self.assertIsNone(read.settlement_hud)
        self.assertIsNone(read.report_hud)
        self.assertEqual(read.issues, ())

    def test_game_main_map(self) -> None:
        read: ScreenRead = read_new("打开地图.png")
        self.assertIs(read.page.page, PageKind.GAME_MAIN)
        self.assertIsNone(read.round_hud)
        self.assertEqual(read.issues, ())

    def test_game_main_city_menu(self) -> None:
        top: ScreenRead = read_new("都市闲趣-顶.png")
        bottom: ScreenRead = read_new("都市闲趣-底.png")
        for read in (top, bottom):
            self.assertIs(read.page.page, PageKind.GAME_MAIN)
            self.assertIsNone(read.round_hud)
            self.assertIsNone(read.setup_hud)
            self.assertEqual(read.issues, ())
        # 「即刻落槌」菜单项出现在都市闲趣页，不能被当成拍卖主页/回合页。
        self.assertNotIn(PageKind.AUCTION_HOME, (top.page.page, bottom.page.page))
        self.assertNotIn(PageKind.AUCTION_ROUND, (top.page.page, bottom.page.page))

    def test_old_round_two_dark_double_and_split_estimate(self) -> None:
        read: ScreenRead = read_old("对局2-第二回合.png")
        self.assertIs(read.page.page, PageKind.AUCTION_ROUND)
        self.assertEqual(read.page.round_no, 2)
        hud: RoundHudObservation = _round(read)
        self.assertIs(hud.buff, FieldBuff.GOLD_DOUBLE)
        self.assertIs(hud.box, BoxType.PEARL_RUSTED)
        self.assertIs(hud.venue, Venue.PEARL)
        self.assertEqual(hud.system_estimate, 108307)
        self.assertEqual(hud.assets, 229841303)
        self.assertEqual(hud.countdown_seconds, 26)
        self.assertIs(hud.display_mode, RoundDisplayMode.NORMAL)
        self.assertTrue(hud.history_complete)
        self.assertEqual(
            [player.name for player in hud.players],
            ["白羽", "爱愿妖精", "冉", "真"],
        )
        self.assertEqual(
            [player.is_myself for player in hud.players],
            [False, True, False, False],
        )
        self.assertEqual(
            [player.bidding_history for player in hud.players],
            [
                (700000, 0, 0, 0, 0, 0),
                (690000, 0, 0, 0, 0, 0),
                (667000, 0, 0, 0, 0, 0),
                (1250000, 0, 0, 0, 0, 0),
            ],
        )
        self.assertEqual(
            hud.infos,
            (TierAvg(quality=Quality.GOLD, value=118080, is_public=True),),
        )

    def test_old_settlement_other_won_heiyu(self) -> None:
        read: ScreenRead = read_old("对局2-路人拍下仓库结算.png")
        self.assertIs(read.page.page, PageKind.AUCTION_SETTLEMENT)
        hud: SettlementHudObservation | None = read.settlement_hud
        self.assertIsNotNone(hud)
        if hud is None:
            return
        self.assertEqual(hud.winner_name, "真")
        self.assertEqual(hud.deal_price, 1234999)
        self.assertEqual(hud.actual_value, 1079903)
        self.assertEqual(hud.profit_loss, -155096)
        self.assertEqual(hud.bonus, 15509)
        self.assertEqual(hud.system_estimate, 1079903)
        self.assertEqual(hud.assets, 229856812)
        self.assertIs(hud.assistant, AssistantRole.HEIYU)
        self.assertEqual(hud.issues, ())

    def test_setup_venue_select_overlay(self) -> None:
        read: ScreenRead = read_new("拍卖主界面-选择会场.png")
        self.assertIs(read.page.page, PageKind.AUCTION_HOME)
        hud: SetupHudObservation = _setup(read)
        self.assertIs(hud.overlay, HomeOverlay.VENUE_SELECT)
        self.assertIsNone(hud.venue)
        self.assertIs(hud.assistant, AssistantRole.UNKNOWN)
        self.assertIsNone(hud.instrument_group)
        self.assertEqual(hud.assets, 228251331)
        self.assertEqual(hud.issues, ())

    def test_setup_instrument_group_unused(self) -> None:
        read: ScreenRead = read_new("拍卖主界面-仪器组未使用时点击仪器栏.png")
        self.assertIs(read.page.page, PageKind.AUCTION_HOME)
        hud: SetupHudObservation = _setup(read)
        self.assertIs(hud.overlay, HomeOverlay.INSTRUMENT_GROUP)
        # 2026-12-20 清单更新后，初级泛用仪器组已录入且可完整确认。
        self.assertIs(hud.instrument_group, InstrumentGroup.GENERAL_BASIC)
        self.assertEqual(hud.assets, 228251331)
        self.assertEqual(hud.issues, ())

    def test_setup_instrument_group_used_supreme(self) -> None:
        read: ScreenRead = read_new(
            "拍卖主界面-仪器组内仪器被使用后-点击仪器栏后的界面.png"
        )
        self.assertIs(read.page.page, PageKind.AUCTION_HOME)
        hud: SetupHudObservation = _setup(read)
        self.assertIs(hud.overlay, HomeOverlay.INSTRUMENT_GROUP)
        self.assertIs(hud.instrument_group, InstrumentGroup.SUPREME)
        self.assertEqual(hud.assets, 227061331)
        self.assertEqual(hud.issues, ())

    def test_setup_instrument_group_full_token_fallback(self) -> None:
        name: str = "拍卖主界面-仪器组内仪器被使用后-点击仪器栏后的界面.png"
        read: ScreenRead = read_new(name)
        image: Image.Image = _new(name)
        # 假读取器所有 rec-only 都返回空：仍应靠全图 token 得到 SUPREME。
        hud: SetupHudObservation = read_setup_hud(
            image, read.tokens, _EmptyOcrReader()
        )
        self.assertIs(hud.overlay, HomeOverlay.INSTRUMENT_GROUP)
        self.assertIs(hud.instrument_group, InstrumentGroup.SUPREME)
        self.assertEqual(hud.assets, 227061331)
        self.assertEqual(hud.issues, ())

    def test_setup_instrument_group_rec_only_fallback_without_tokens(self) -> None:
        image: Image.Image = Image.new("RGB", (1920, 1080), (0, 0, 0))
        tokens: tuple[OcrToken, ...] = page_tokens("仪器组合", "内含下列仪器")
        reader: _RegionMapOcrReader = _RegionMapOcrReader(
            {hud_module.SETUP_GROUP_TOP_REGION: "至尊仪器组"}
        )
        hud: SetupHudObservation = read_setup_hud(image, tokens, reader)
        self.assertIs(hud.overlay, HomeOverlay.INSTRUMENT_GROUP)
        self.assertIs(hud.instrument_group, InstrumentGroup.SUPREME)

    def test_setup_instrument_group_stable_across_consecutive_interprets(self) -> None:
        used: str = "拍卖主界面-仪器组内仪器被使用后-点击仪器栏后的界面.png"
        sequence: tuple[str, ...] = (
            used,
            "拍卖主界面-选择会场.png",
            used,
            "拍卖主界面-仪器组未使用时点击仪器栏.png",
            used,
        )
        groups: list[InstrumentGroup | None] = []
        for name in sequence:
            read: ScreenRead = _interpreter().interpret(_new(name))
            self.assertIs(read.page.page, PageKind.AUCTION_HOME)
            setup: SetupHudObservation = _setup(read)
            groups.append(setup.instrument_group)
        self.assertEqual(
            groups,
            [
                InstrumentGroup.SUPREME,
                None,
                InstrumentGroup.SUPREME,
                InstrumentGroup.GENERAL_BASIC,
                InstrumentGroup.SUPREME,
            ],
        )


if __name__ == "__main__":
    unittest.main()
