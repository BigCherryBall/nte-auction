"""P3 感知层 HUD/OCR 测试：纯函数分类解析 + 真实截图只读回归。

真实截图测试会真正调用 RapidOCR（首次约 4s/张），整套约 1 分钟。
测试只读 fixtures，不读取 data/，不修改任何截图。
"""

from __future__ import annotations

import importlib.util
import unittest
from collections.abc import Sequence
from pathlib import Path

from PIL import Image, ImageDraw

from nte_auction.domain.enums import BoxType, InstrumentGroup, PageKind, Venue
from nte_auction.models.bidding import AssistantRole
from nte_auction.models.catalog import Quality
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.valuation.contracts import (
    CellsAvg,
    InfoObservation,
    TierAvg,
    TierCells,
    TierCount,
    TierSetCount,
    TierSum,
    TotalCells,
    TotalCount,
)
from nte_auction.perception import hud as hud_module
from nte_auction.perception.hud import (
    ReadOnlyInterpreter,
    ReportHudObservation,
    ReportRowObservation,
    ScreenRead,
    SelfDetection,
    SettlementHudObservation,
    SetupHudObservation,
    detect_self_player,
    measure_nameplate_orange_ratios,
    read_report_hud,
    read_setup_hud,
    read_settlement_hud,
)
from nte_auction.perception.ocr import (
    OcrReader,
    OcrRegion,
    OcrToken,
    RapidOcrReader,
    RawOcrTexts,
    tokens_from_detection,
)
from nte_auction.perception.observations import (
    InfoParseResult,
    RevealedBid,
    RevealedBidKind,
    RoundDisplayMode,
    RoundHudObservation,
    merge_info_observations,
    parse_info_observations,
    parse_info_statement,
    parse_info_window,
)
from nte_auction.perception.page import (
    HomeOverlay,
    PageMatch,
    RoundNumberMatch,
    RoundOverlay,
    classify_home_overlay,
    classify_page,
    classify_round_overlay,
    find_current_venue,
    find_round_number,
    match_round_number,
)
from nte_auction.perception.parsing import (
    AmountParseError,
    DisplayModeResolution,
    HistoryValue,
    count_slot_header_digits,
    parse_assets_text,
    parse_box_type,
    parse_countdown_seconds,
    parse_estimate_texts,
    parse_field_buff,
    parse_history_value,
    parse_level_text,
    parse_money,
    parse_revealed_bid,
    resolve_display_mode,
    venue_for_box,
)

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


def info_block(header: str, body: str, top: int) -> tuple[OcrToken, ...]:
    """构造情报窗口的一张卡片（标题+正文）；标题字号高于正文。"""
    header_height: int = 39 if header == "下午茶" else 33
    return (
        token(header, 773, top, width=max(120, len(header) * 22), height=header_height),
        token(body, 774, top + 52, width=max(300, len(body) * 22), height=27),
    )


def public_info(body: str) -> tuple[OcrToken, ...]:
    return info_block("拍卖师公开情报", body, 279)


def joined_info_block(header: str, body: str) -> tuple[OcrToken, ...]:
    return info_block(header, body, 279)


# ---------------------------------------------------------------------------
# 假 OCR（测试用）
# ---------------------------------------------------------------------------


class _FakeRecOutput:
    txts: Sequence[str] | None
    scores: Sequence[float] | None

    def __init__(self, txts: Sequence[str] | None, scores: Sequence[float] | None) -> None:
        self.txts = txts
        self.scores = scores


class _FakeDetection:
    boxes: Sequence[Sequence[Sequence[float]]] | None
    txts: Sequence[str] | None
    scores: Sequence[float] | None

    def __init__(
        self,
        boxes: Sequence[Sequence[Sequence[float]]] | None,
        txts: Sequence[str] | None,
        scores: Sequence[float] | None,
    ) -> None:
        self.boxes = boxes
        self.txts = txts
        self.scores = scores


class _FakeEngine:
    """记录每次调用的三个模式参数，并返回预设结果。"""

    calls: list[tuple[bool, bool, bool]]
    detection: _FakeDetection
    rec: _FakeRecOutput

    def __init__(self, detection: _FakeDetection, rec: _FakeRecOutput) -> None:
        self.calls = []
        self.detection = detection
        self.rec = rec

    def __call__(
        self,
        image: Image.Image,
        *,
        use_det: bool,
        use_cls: bool,
        use_rec: bool,
    ) -> RawOcrTexts | None:
        self.calls.append((use_det, use_cls, use_rec))
        if use_det and use_cls and use_rec:
            return self.detection
        return self.rec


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


class _CountingOcrReader(OcrReader):
    """统计全图 OCR 次数的假读取器（验证解释器的 token LRU 缓存）。"""

    read_image_calls: int

    def __init__(self) -> None:
        self.read_image_calls = 0

    def read_image(self, image: Image.Image) -> tuple[OcrToken, ...]:
        self.read_image_calls += 1
        return ()

    def read_region(self, image: Image.Image, region: OcrRegion) -> str:
        return ""


def _box(x0: float, y0: float, x1: float, y1: float) -> list[list[float]]:
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


# ---------------------------------------------------------------------------
# OCR 基础设施
# ---------------------------------------------------------------------------


class OcrInfrastructureTests(unittest.TestCase):
    def test_region_and_token_validation(self) -> None:
        region: OcrRegion = OcrRegion(1, 2, 11, 22)
        self.assertEqual(region.width, 10)
        self.assertEqual(region.height, 20)
        with self.assertRaises(ValueError):
            OcrRegion(10, 0, 10, 20)
        with self.assertRaises(ValueError):
            OcrRegion(-1, 0, 10, 20)
        with self.assertRaises(ValueError):
            OcrToken(text="x", confidence=1.5, x0=0, y0=0, x1=10, y1=10)
        with self.assertRaises(ValueError):
            OcrToken(text="x", confidence=0.5, x0=10, y0=0, x1=5, y1=10)

    def test_tokens_from_detection_sorts_and_skips_bad_entries(self) -> None:
        boxes: list[list[list[float]]] = [
            _box(100.0, 30.0, 150.0, 50.0),
            _box(0.0, 0.0, 80.0, 20.0),
        ]
        detection: _FakeDetection = _FakeDetection(
            boxes=boxes,
            txts=["第二行", "第一行"],
            scores=[0.9],
        )
        tokens: tuple[OcrToken, ...] = tokens_from_detection(detection)
        self.assertEqual([item.text for item in tokens], ["第一行", "第二行"])
        self.assertAlmostEqual(tokens[0].confidence, 0.0)
        self.assertAlmostEqual(tokens[1].confidence, 0.9)

        no_boxes: _FakeDetection = _FakeDetection(boxes=None, txts=["甲"], scores=[1.0])
        self.assertEqual(tokens_from_detection(no_boxes), ())
        no_txts: _FakeDetection = _FakeDetection(
            boxes=[_box(0.0, 0.0, 1.0, 1.0)], txts=None, scores=None
        )
        self.assertEqual(tokens_from_detection(no_txts), ())
        # boxes 比 txts 短：多出来的文字被跳过；bad box 也被跳过。
        short: _FakeDetection = _FakeDetection(
            boxes=[_box(0.0, 0.0, 10.0, 10.0)],
            txts=["保留", "丢弃"],
            scores=[0.5, 0.5],
        )
        self.assertEqual([item.text for item in tokens_from_detection(short)], ["保留"])
        ragged: _FakeDetection = _FakeDetection(
            boxes=[[[1.0]]], txts=["坏框"], scores=[0.9]
        )
        self.assertEqual(tokens_from_detection(ragged), ())

    def test_every_engine_call_sets_three_mode_flags(self) -> None:
        detection: _FakeDetection = _FakeDetection(
            boxes=[_box(0.0, 0.0, 20.0, 20.0)],
            txts=["全场"],
            scores=[0.99],
        )
        rec: _FakeRecOutput = _FakeRecOutput(txts=["当前估价：１２３"], scores=[0.9])
        engine: _FakeEngine = _FakeEngine(detection=detection, rec=rec)
        reader: RapidOcrReader = RapidOcrReader(engine=engine)
        image: Image.Image = Image.new("RGB", (32, 32), (0, 0, 0))

        first: tuple[OcrToken, ...] = reader.read_image(image)
        text: str = reader.read_region(image, OcrRegion(0, 0, 10, 10))
        second: tuple[OcrToken, ...] = reader.read_image(image)

        self.assertEqual(
            engine.calls,
            [(True, True, True), (False, False, True), (True, True, True)],
        )
        self.assertEqual(first[0].text, "全场")
        self.assertEqual(second[0].text, "全场")
        self.assertEqual(text, "当前估价:123")

    def test_read_region_empty_result(self) -> None:
        rec: _FakeRecOutput = _FakeRecOutput(txts=(), scores=())
        detection: _FakeDetection = _FakeDetection(boxes=None, txts=None, scores=None)
        reader: RapidOcrReader = RapidOcrReader(
            engine=_FakeEngine(detection=detection, rec=rec)
        )
        image: Image.Image = Image.new("RGB", (32, 32), (0, 0, 0))
        self.assertEqual(reader.read_region(image, OcrRegion(0, 0, 10, 10)), "")
        # 完全落在图外的区域也返回空串，不抛异常。
        self.assertEqual(reader.read_region(image, OcrRegion(100, 100, 200, 200)), "")

    def test_interpreter_token_cache_lru(self) -> None:
        reader: _CountingOcrReader = _CountingOcrReader()
        interpreter: ReadOnlyInterpreter = ReadOnlyInterpreter(ocr=reader)
        first: Image.Image = Image.new("RGB", (1920, 1080), (0, 0, 0))
        second: Image.Image = Image.new("RGB", (1920, 1080), (1, 1, 1))
        for image in (first, second, first, second, first):
            read: ScreenRead = interpreter.interpret(image)
            self.assertIs(read.page.page, PageKind.UNKNOWN)
        # 两张图交替解释 5 次，只应各做一次全图 OCR。
        self.assertEqual(reader.read_image_calls, 2)


# ---------------------------------------------------------------------------
# 页面分类 / 弹层
# ---------------------------------------------------------------------------


class PageClassificationTests(unittest.TestCase):
    def test_exit_confirm(self) -> None:
        tokens: tuple[OcrToken, ...] = page_tokens(
            "确认退出",
            "是否退出当前竞拍会场？退出将视为放弃竞拍，且不返还本局入场费。",
        )
        match: PageMatch = classify_page(tokens)
        self.assertIs(match.page, PageKind.EXIT_CONFIRM)
        self.assertEqual(match.round_no, 0)
        self.assertGreaterEqual(match.confidence, 0.95)
        self.assertIn("确认退出", match.signals)

    def test_priority_exit_beats_round_and_settlement(self) -> None:
        by_round: PageMatch = classify_page(
            page_tokens("竞拍第3回合", "确认退出")
        )
        self.assertIs(by_round.page, PageKind.EXIT_CONFIRM)
        by_settlement: PageMatch = classify_page(
            page_tokens("竞拍结束", "最终成交价", "实际价值", "确认退出")
        )
        self.assertIs(by_settlement.page, PageKind.EXIT_CONFIRM)

    def test_report_page(self) -> None:
        by_title: PageMatch = classify_page(page_tokens("玩家列表"))
        self.assertIs(by_title.page, PageKind.REPORT)
        self.assertIn("玩家列表", by_title.signals)
        by_buttons: PageMatch = classify_page(
            page_tokens("举报", "举报", "举报", "UID:100000000001", "UID:100000000002")
        )
        self.assertIs(by_buttons.page, PageKind.REPORT)
        self.assertTrue(any("举报" in signal for signal in by_buttons.signals))
        not_report: PageMatch = classify_page(page_tokens("举报", "UID:218032429018"))
        self.assertIs(not_report.page, PageKind.UNKNOWN)

    def test_settlement_page(self) -> None:
        match: PageMatch = classify_page(
            page_tokens("竞拍结束", "最终成交价", "实际价值", "竞拍表现")
        )
        self.assertIs(match.page, PageKind.AUCTION_SETTLEMENT)
        self.assertEqual(match.round_no, 0)
        self.assertIn("竞拍结束", match.signals)
        combo: PageMatch = classify_page(page_tokens("最终成交价", "实际价值"))
        self.assertIs(combo.page, PageKind.AUCTION_SETTLEMENT)
        # 结算优先于回合页文字。
        settled_round: PageMatch = classify_page(page_tokens("竞拍第3回合", "竞拍结束"))
        self.assertIs(settled_round.page, PageKind.AUCTION_SETTLEMENT)

    def test_round_number_forms(self) -> None:
        cases: dict[str, int] = {
            "竞拍第1回合": 1,
            "竞拍第 ２ 回合": 2,
            "竞拍第3回合": 3,
            "竞拍第４回合": 4,
            "竞拍第5回合": 5,
            "竞拍第６回合": 6,
            "竞拍第一回合": 1,
            "竞拍第二回合": 2,
            "竞拍第 三 回合": 3,
            "竞拍第四回合": 4,
            "竞拍第五回合": 5,
            "竞拍第六回合": 6,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(match_round_number(text), expected)
                found: RoundNumberMatch | None = find_round_number(text)
                self.assertIsNotNone(found)
                if found is not None:
                    self.assertEqual(found.round_no, expected)
                match: PageMatch = classify_page(page_tokens(text))
                self.assertIs(match.page, PageKind.AUCTION_ROUND)
                self.assertEqual(match.round_no, expected)

    def test_round_number_invalid(self) -> None:
        for text in (
            "竞拍第7回合",
            "竞拍第0回合",
            "第1回合",
            "第一回合",
            "竞拍第七回合",
            "显示第一回合展示的8件藏品",
            "",
        ):
            with self.subTest(text=text):
                self.assertEqual(match_round_number(text), 0)
                self.assertIsNone(find_round_number(text))

    def test_auction_home_phrases(self) -> None:
        phrases: tuple[str, ...] = (
            "开始匹配",
            "请选择一个拍卖场",
            "仪器组合",
            "一键补全",
            "匹配成功后将扣除入场费20,000，是否继续？",
            "当前：真珠场",
            "选择会场",
        )
        for phrase in phrases:
            with self.subTest(phrase=phrase):
                match: PageMatch = classify_page(page_tokens(phrase))
                self.assertIs(match.page, PageKind.AUCTION_HOME)
                self.assertEqual(match.round_no, 0)

    def test_game_main_pages_and_city_menu_is_not_auction(self) -> None:
        cases: tuple[tuple[str, ...], ...] = (
            ("都市闲趣", "大亨计划激励金", "即刻落槌"),
            ("进入慢走模式，按左Ctrl可以退出", "都市传说「空号」"),
            ("新赫兰德区", "足迹点 74%", "异象委托"),
            ("打开地图",),
        )
        for texts in cases:
            with self.subTest(texts=texts):
                match: PageMatch = classify_page(page_tokens(*texts))
                self.assertIs(match.page, PageKind.GAME_MAIN)
        # 都市闲趣里的「即刻落槌」菜单不能把页面误判成拍卖场/回合。
        city: PageMatch = classify_page(page_tokens("都市闲趣", "即刻落槌"))
        self.assertIs(city.page, PageKind.GAME_MAIN)
        self.assertNotEqual(city.page, PageKind.AUCTION_HOME)
        self.assertNotEqual(city.page, PageKind.AUCTION_ROUND)

    def test_unknown_pages_are_not_guessed(self) -> None:
        self.assertIs(classify_page(()).page, PageKind.UNKNOWN)
        self.assertEqual(classify_page(()).confidence, 0.0)
        for texts in (("一段无关文字",), ("UID:218032429018",), ("出价",), ("我的资产",)):
            with self.subTest(texts=texts):
                self.assertIs(classify_page(page_tokens(*texts)).page, PageKind.UNKNOWN)

    def test_current_venue(self) -> None:
        self.assertIs(find_current_venue("当前：真珠场"), Venue.PEARL)
        self.assertIs(find_current_venue("当前:珊瑚场"), Venue.CORAL)
        self.assertIs(find_current_venue("当前 海贝场"), Venue.SEA_SHELL)
        self.assertIsNone(find_current_venue("海贝场 珊瑚场 真珠场"))

    def test_home_overlays(self) -> None:
        self.assertIs(
            classify_home_overlay(page_tokens("开始匹配", "当前：真珠场")),
            HomeOverlay.NONE,
        )
        self.assertIs(
            classify_home_overlay(page_tokens("请选择一个拍卖场", "海贝场")),
            HomeOverlay.VENUE_SELECT,
        )
        self.assertIs(
            classify_home_overlay(page_tokens("仪器组合", "内含下列仪器", "一键补全")),
            HomeOverlay.INSTRUMENT_GROUP,
        )
        self.assertIs(
            classify_home_overlay(page_tokens("是否消耗20,000金贝铢一键补全？")),
            HomeOverlay.REFILL_CONFIRM,
        )
        self.assertIs(
            classify_home_overlay(
                page_tokens("匹配成功后将扣除入场费20,000，是否继续？")
            ),
            HomeOverlay.START_CONFIRM,
        )

    def test_round_overlay(self) -> None:
        entry: tuple[OcrToken, ...] = page_tokens(
            "确认出价", "请输入你愿意出的价格", "推荐出价参考：800,000"
        )
        self.assertIs(classify_round_overlay(entry), RoundOverlay.BID_ENTRY)
        self.assertIs(
            classify_round_overlay(page_tokens("竞拍第2回合", "出价")),
            RoundOverlay.NONE,
        )
        self.assertIs(
            classify_round_overlay(page_tokens("确认退出", "是否退出当前竞拍")),
            RoundOverlay.NONE,
        )


# ---------------------------------------------------------------------------
# 数值 / 枚举解析
# ---------------------------------------------------------------------------


class ValueParsingTests(unittest.TestCase):
    def test_parse_money(self) -> None:
        cases: dict[str, int] = {
            "888.89K": 888890,
            "1.25M": 1250000,
            "2M": 2000000,
            "700K": 700000,
            "1.39M": 1390000,
            "0": 0,
            "45,038": 45038,
            "11,287,807": 11287807,
            "-541,820": -541820,
            "−1,115,796": -1115796,
            "+7,784,511": 7784511,
            "  1,170,000。": 1170000,
            "1115796": 1115796,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_money(text), expected)
        for bad in ("", "S", "C", "N688", "G90K", "第1名", "1,25,000", "5,200,00", "00", "1.5"):
            with self.subTest(bad=bad):
                with self.assertRaises(AmountParseError):
                    parse_money(bad)

    def test_parse_countdown(self) -> None:
        self.assertEqual(parse_countdown_seconds("00:44"), 44)
        self.assertEqual(parse_countdown_seconds("01:05"), 65)
        self.assertEqual(parse_countdown_seconds(" 00:31 "), 31)
        with self.assertRaises(ValueError):
            parse_countdown_seconds("00:60")
        with self.assertRaises(ValueError):
            parse_countdown_seconds("44")

    def test_parse_estimate_texts_handles_split_line(self) -> None:
        self.assertEqual(parse_estimate_texts(["当前估价：45,038"]), 45038)
        self.assertEqual(parse_estimate_texts(["当前估价：11,287,807"]), 11287807)
        self.assertEqual(parse_estimate_texts(["当前估价：", "750,401"]), 750401)
        # 旧截图：“当前估价：1” + “108,307”，标签行尾的 1 是下一行首数字的重复。
        self.assertEqual(parse_estimate_texts(["当前估价：1", "108,307"]), 108307)
        self.assertEqual(parse_estimate_texts(["当前估价：1", "1,173,232"]), 1173232)
        with self.assertRaises(AmountParseError):
            parse_estimate_texts(["当前估价：5,200,00"])
        # 畸形金额绝不能被截成“某个能解析的尾段”；必须整段失败。
        for malformed in (
            "当前估价：165,99",
            "当前估价：226,832,91",
            "当前估价：1,23,456",
            "当前估价：888.8.9K",
            "当前估价：123,4567",
        ):
            with self.subTest(malformed=malformed):
                with self.assertRaises(AmountParseError):
                    parse_estimate_texts([malformed])
        # 下一行不是金额时也不能从无关文本中抓数字。
        with self.assertRaises(AmountParseError):
            parse_estimate_texts(["当前估价：", "00:31"])
        # 首行尾数字 + 下一行畸形/丢逗号/缩写：不能静默退回尾数字 1。
        for broken_following in ("108,30", "165,99", "00:31", "108307", "108.3K"):
            with self.subTest(broken_following=broken_following):
                with self.assertRaises(AmountParseError):
                    parse_estimate_texts(["当前估价：1", broken_following])
        with self.assertRaises(AmountParseError):
            parse_estimate_texts(["没有标签"])

    def test_parse_assets_text(self) -> None:
        self.assertEqual(parse_assets_text("我的资产 228,251,331"), 228251331)
        self.assertEqual(parse_assets_text("我的资产226,981,331"), 226981331)
        self.assertEqual(parse_assets_text("228,251,331"), 228251331)
        with self.assertRaises(AmountParseError):
            parse_assets_text("我的资产")

    def test_parse_level_text_keeps_digit_zero_and_rejects_ambiguous_letters(self) -> None:
        self.assertEqual(parse_level_text("59"), 59)
        self.assertEqual(parse_level_text("0"), 0)
        # O/o/〇/○ 可能是真 0，也可能是别的数字漏笔画；不猜成“已退出”。
        for bad in ("", "O", "o", "〇", "○", "S", "5S", "99级"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    parse_level_text(bad)

    def test_parse_history_values(self) -> None:
        cases: dict[str, tuple[int, bool]] = {
            "888.89K": (888890, False),
            "1.25M": (1250000, False),
            "2M": (2000000, False),
            "700K": (700000, False),
            "1.39M": (1390000, False),
            "0": (0, False),
            "1,170,000": (1170000, False),
            "700000": (700000, False),
            "第1名": (1, True),
            "第4名": (4, True),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                parsed: HistoryValue = parse_history_value(text)
                self.assertTrue(parsed.ok)
                self.assertEqual(parsed.value, expected[0])
                self.assertEqual(parsed.is_rank, expected[1])
        # 空槽误识别（S/3/C/1/N688/G90K）必须被丢弃。
        for bad in ("", "S", "3", "C", "1", "8", "N688", "G90K", "00", "第5名"):
            with self.subTest(bad=bad):
                parsed: HistoryValue = parse_history_value(bad)
                self.assertFalse(parsed.ok)
                self.assertEqual(parsed.value, 0)
        # 正式历史槽允许最小出价 1..999（HUD 读取时显式开启）；空槽噪声默认仍拒绝。
        self.assertTrue(parse_history_value("1", allow_small_int=True).ok)
        self.assertEqual(parse_history_value("1", allow_small_int=True).value, 1)
        self.assertEqual(parse_history_value("999", allow_small_int=True).value, 999)
        for bad_small in ("00", "01", "1000x", "S", "C"):
            self.assertFalse(
                parse_history_value(bad_small, allow_small_int=True).ok
            )

    def test_parse_revealed_bid(self) -> None:
        cases: dict[str, tuple[RevealedBidKind, int]] = {
            "888,888": (RevealedBidKind.AMOUNT, 888888),
            "320,000": (RevealedBidKind.AMOUNT, 320000),
            "0": (RevealedBidKind.AMOUNT, 0),
            "1,350,000": (RevealedBidKind.AMOUNT, 1350000),
            "第1名": (RevealedBidKind.RANK, 1),
            "第4名": (RevealedBidKind.RANK, 4),
            "第 1 名": (RevealedBidKind.RANK, 1),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                bid: RevealedBid | None = parse_revealed_bid(2, text)
                self.assertIsNotNone(bid)
                if bid is not None:
                    self.assertEqual(bid.player_index, 2)
                    self.assertIs(bid.kind, expected[0])
                    self.assertEqual(bid.value, expected[1])
        for bad in ("", "1", "00", "O0", "第5名", "第0名", "UUC"):
            with self.subTest(bad=bad):
                self.assertIsNone(parse_revealed_bid(0, bad))

    def test_count_slot_header_digits_and_display_modes(self) -> None:
        self.assertEqual(count_slot_header_digits(["1②3④4⑤", "1②345"]), 11)
        self.assertEqual(count_slot_header_digits(["", "一", "UUC"]), 0)
        normal_slots: tuple[str, ...] = ("1②3④4⑤", "1②345", "1②③④4⑤", "1②345")
        reveal_junk: tuple[str, ...] = ("UUC", "UUC", "UUC", "UUL")
        normal: DisplayModeResolution = resolve_display_mode(normal_slots, reveal_junk)
        self.assertIs(normal.mode, RoundDisplayMode.NORMAL)
        self.assertEqual(normal.revealed_bids, (None, None, None, None))

        complete_amounts: DisplayModeResolution = resolve_display_mode(
            ("", "", "", ""), ("888,888", "320,000", "890,000", "0")
        )
        self.assertIs(complete_amounts.mode, RoundDisplayMode.BID_REVEAL_COMPLETE)
        amounts: list[int] = [
            bid.amount for bid in complete_amounts.revealed_bids if bid is not None
        ]
        self.assertEqual(amounts, [888888, 320000, 890000, 0])

        complete_ranks: DisplayModeResolution = resolve_display_mode(
            ("", "", "", ""), ("第1名", "第4名", "第2名", "第3名")
        )
        self.assertIs(complete_ranks.mode, RoundDisplayMode.BID_REVEAL_COMPLETE)
        ranks: list[int] = [
            bid.rank for bid in complete_ranks.revealed_bids if bid is not None
        ]
        self.assertEqual(ranks, [1, 4, 2, 3])

        partial_amounts: DisplayModeResolution = resolve_display_mode(
            ("", "", "", ""), ("1,350,000", "590,000", "1", "")
        )
        self.assertIs(partial_amounts.mode, RoundDisplayMode.BID_REVEAL_PARTIAL)
        self.assertIsNotNone(partial_amounts.revealed_bids[0])
        self.assertIsNotNone(partial_amounts.revealed_bids[1])
        self.assertIsNone(partial_amounts.revealed_bids[2])
        self.assertIsNone(partial_amounts.revealed_bids[3])

        partial_ranks: DisplayModeResolution = resolve_display_mode(
            ("一", "", "", ""), ("第3名", "第4名", "第2名", "")
        )
        self.assertIs(partial_ranks.mode, RoundDisplayMode.BID_REVEAL_PARTIAL)
        self.assertEqual(
            [None if bid is None else bid.rank for bid in partial_ranks.revealed_bids],
            [3, 4, 2, None],
        )

        # 槽位 rec-only 失手时，全图独立 1..5 token 可作为 NORMAL 的兜底信号。
        fallback: DisplayModeResolution = resolve_display_mode(
            ("", "", "", ""), ("UUC", "UUC", "UUC", "UUL"), 2
        )
        self.assertIs(fallback.mode, RoundDisplayMode.NORMAL)
        # 完全没有证据 → 按“无槽位数字即公示”的规则落到 PARTIAL（不伪造历史）。
        empty: DisplayModeResolution = resolve_display_mode(
            ("", "", "", ""), ("", "", "", "")
        )
        self.assertIs(empty.mode, RoundDisplayMode.BID_REVEAL_PARTIAL)

    def test_parse_field_buff(self) -> None:
        cases: dict[str, FieldBuff] = {
            "标准对局": FieldBuff.STANDARD,
            "⑨天黑了": FieldBuff.DARK,
            "闪耀之心": FieldBuff.SHINING_HEART,
            "福利多多": FieldBuff.WELFARE,
            "一首情报": FieldBuff.ONE_INTEL,
            "一首情報": FieldBuff.ONE_INTEL,
            "加倍！": FieldBuff.PURPLE_DOUBLE,
            "加倍！！！": FieldBuff.GOLD_DOUBLE,
            "加倍！!!": FieldBuff.GOLD_DOUBLE,
            "⑨加倍！！！": FieldBuff.GOLD_DOUBLE,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertIs(parse_field_buff(text), expected)
        for bad in ("", "清空", "加倍", "加倍。", "随机展示"):
            with self.subTest(bad=bad):
                self.assertIsNone(parse_field_buff(bad))

    def test_parse_box_type_and_venue(self) -> None:
        for box in BoxType:
            with self.subTest(box=box.value):
                self.assertIs(parse_box_type(box.value), box)
                self.assertIs(parse_box_type(box.value + "（高级藏品概率提升）"), box)
        self.assertIs(parse_box_type("璀璨保险箱（宝石类概率提升）"), BoxType.PEARL_BRIGHT)
        self.assertIs(parse_box_type("完整的包裹"), BoxType.SHELL_COMPLETE)
        self.assertIsNone(parse_box_type("完整的"))
        self.assertIsNone(parse_box_type("不存在的容器"))
        for box in BoxType:
            with self.subTest(box=box.value):
                venue: Venue = venue_for_box(box)
                if "保险箱" in box.value:
                    self.assertIs(venue, Venue.PEARL)
                elif "宝箱" in box.value:
                    self.assertIs(venue, Venue.CORAL)
                else:
                    self.assertIs(venue, Venue.SEA_SHELL)


# ---------------------------------------------------------------------------
# 情报解析
# ---------------------------------------------------------------------------


class InfoObservationTests(unittest.TestCase):
    def test_all_info_statement_kinds(self) -> None:
        cases: tuple[tuple[str, InfoObservation], ...] = (
            ("本局内所有藏品的总件数为26件。", TotalCount(n=26, is_public=True)),
            ("本局内所有藏品所占格数为142。", TotalCells(n=142, is_public=True)),
            (
                "本局内所有紫色品质藏品的总数量为7件。",
                TierCount(quality=Quality.PURPLE, n=7, is_public=True),
            ),
            (
                "本局内所有金色品质藏品的平均价值为118,080。",
                TierAvg(quality=Quality.GOLD, value=118080, is_public=True),
            ),
            (
                "本局内所有金色品质藏品的总额为214,388。",
                TierSum(quality=Quality.GOLD, value=214388, is_public=True),
            ),
            (
                "本局内所有蓝色品质藏品的所占格数为23。",
                TierCells(quality=Quality.BLUE, n=23, is_public=True),
            ),
            (
                "本局内紫色，金色和红色品质藏品的总件数为14件。",
                TierSetCount(
                    qualities=(Quality.PURPLE, Quality.GOLD, Quality.RED),
                    n=14,
                    is_public=True,
                ),
            ),
            (
                "本局内 9 格藏品的平均价值为 70,000。",
                CellsAvg(cells=9, value=70000, is_public=True),
            ),
            (
                "本局内2格藏品的平均价值为25,000。",
                CellsAvg(cells=2, value=25000, is_public=True),
            ),
        )
        for statement, expected in cases:
            with self.subTest(statement=statement):
                parsed: InfoObservation | None = parse_info_statement(
                    statement, is_public=True
                )
                self.assertEqual(parsed, expected)
                result: InfoParseResult = parse_info_window(public_info(statement))
                self.assertEqual(result.observations, (expected,))
                self.assertEqual(result.issues, ())

    def test_info_tolerates_missing_punctuation_and_commas(self) -> None:
        cases: tuple[tuple[str, InfoObservation], ...] = (
            (
                "本局内所有紫色品质藏品的总数量为8件",
                TierCount(quality=Quality.PURPLE, n=8, is_public=True),
            ),
            (
                "本局内所有紫色品质藏品的总数量8件",
                TierCount(quality=Quality.PURPLE, n=8, is_public=True),
            ),
            (
                "本局内所有金色品质藏品的平均价值为118080。",
                TierAvg(quality=Quality.GOLD, value=118080, is_public=True),
            ),
            (
                "本局内 9 格藏品的平均价值 70,000",
                CellsAvg(cells=9, value=70000, is_public=True),
            ),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(parse_info_statement(text, is_public=True), expected)

    def test_is_public_is_attributed_by_card_header(self) -> None:
        tokens: tuple[OcrToken, ...] = (
            public_info("本局内所有金色品质藏品的总额为214,388。")
            + info_block(
                "下午茶",
                "本局内所有紫色品质藏品的总数量为8件。",
                426,
            )
            + info_block(
                "超级鉴定仪器",
                "本局内所有金色品质藏品的平均价值为118,080。",
                579,
            )
        )
        result: InfoParseResult = parse_info_window(tokens)
        self.assertEqual(result.issues, ())
        self.assertEqual(
            result.observations,
            (
                TierSum(quality=Quality.GOLD, value=214388, is_public=True),
                TierCount(quality=Quality.PURPLE, n=8, is_public=False),
                TierAvg(quality=Quality.GOLD, value=118080, is_public=False),
            ),
        )

    def test_duplicate_statements_are_deduped(self) -> None:
        tokens: tuple[OcrToken, ...] = (
            public_info("本局内所有紫色品质藏品的总数量为8件。")
            + info_block(
                "拍卖师公开情报",
                "本局内所有紫色品质藏品的总数量为8件。",
                426,
            )
        )
        result: InfoParseResult = parse_info_window(tokens)
        self.assertEqual(
            result.observations,
            (TierCount(quality=Quality.PURPLE, n=8, is_public=True),),
        )
        self.assertEqual(result.issues, ())

    def test_non_statement_body_is_ignored_and_garbage_statement_gets_issue(self) -> None:
        skipped: InfoParseResult = parse_info_window(
            info_block("拍卖师公开情报", "随机展示3件藏品。", 279)
        )
        self.assertEqual(skipped.observations, ())
        self.assertEqual(skipped.issues, ())
        broken: InfoParseResult = parse_info_window(
            public_info("本局内一段无法解析的话")
        )
        self.assertEqual(broken.observations, ())
        self.assertTrue(broken.issues)
        self.assertTrue(any("无法解析" in issue for issue in broken.issues))
        self.assertIsNone(parse_info_statement("随机展示3件藏品。", is_public=True))
        with self.assertRaises(ValueError):
            parse_info_statement("本局内一段无法解析的话", is_public=True)

    def test_parse_info_observations_without_window_geometry(self) -> None:
        # 纯函数：传入的 token 都不在窗口内时，按原样解析（便于文字单测）。
        tokens: tuple[OcrToken, ...] = (
            token("拍卖师公开情报", 0, 0, width=160, height=33),
            token("本局内所有藏品的总件数为26件。", 0, 52, width=400, height=27),
        )
        self.assertEqual(
            parse_info_observations(tokens),
            (TotalCount(n=26, is_public=True),),
        )

    def test_merge_info_observations(self) -> None:
        existing: tuple[InfoObservation, ...] = (
            TierCount(quality=Quality.PURPLE, n=8, is_public=True),
            TotalCount(n=26, is_public=True),
        )
        new: tuple[InfoObservation, ...] = (
            TierCount(quality=Quality.PURPLE, n=8, is_public=True),
            TierAvg(quality=Quality.GOLD, value=118080, is_public=True),
        )
        merged: tuple[InfoObservation, ...] = merge_info_observations(existing, new)
        self.assertEqual(
            merged,
            (
                TierCount(quality=Quality.PURPLE, n=8, is_public=True),
                TotalCount(n=26, is_public=True),
                TierAvg(quality=Quality.GOLD, value=118080, is_public=True),
            ),
        )
        # 同一选择器但数值不同的“矛盾观测”都保留，不悄悄选一个。
        conflicting: tuple[InfoObservation, ...] = merge_info_observations(
            merged, (TierCount(quality=Quality.PURPLE, n=9, is_public=True),)
        )
        self.assertEqual(len(conflicting), 4)


# ---------------------------------------------------------------------------
# 自己检测（橙色名牌）
# ---------------------------------------------------------------------------


class SelfDetectionTests(unittest.TestCase):
    def test_orange_nameplate_detects_self_row(self) -> None:
        image: Image.Image = Image.new("RGB", (1920, 1080), (0, 0, 0))
        draw: ImageDraw.ImageDraw = ImageDraw.Draw(image)
        draw.rectangle((150, 360, 349, 389), fill=(230, 130, 40))
        detection: SelfDetection = detect_self_player(image)
        self.assertTrue(detection.found)
        self.assertEqual(detection.index, 1)
        ratios: tuple[float, float, float, float] = detection.ratios
        self.assertGreater(ratios[1], 0.2)
        self.assertLess(ratios[0], 0.01)
        self.assertLess(ratios[2], 0.01)
        self.assertLess(ratios[3], 0.01)

    def test_black_image_has_no_self(self) -> None:
        image: Image.Image = Image.new("RGB", (1920, 1080), (0, 0, 0))
        detection: SelfDetection = detect_self_player(image)
        self.assertFalse(detection.found)
        self.assertEqual(detection.ratios, (0.0, 0.0, 0.0, 0.0))
        with self.assertRaises(ValueError):
            measure_nameplate_orange_ratios(Image.new("RGB", (100, 100), (0, 0, 0)))

    def test_gray_banner_is_not_orange(self) -> None:
        image: Image.Image = Image.new("RGB", (1920, 1080), (0, 0, 0))
        draw: ImageDraw.ImageDraw = ImageDraw.Draw(image)
        draw.rectangle((140, 500, 420, 560), fill=(70, 70, 80))
        detection: SelfDetection = detect_self_player(image)
        self.assertFalse(detection.found)


# ---------------------------------------------------------------------------
# 文本构造的 HUD 解析（假 OCR 读取器，快速）
# ---------------------------------------------------------------------------


class TextHudConstructionTests(unittest.TestCase):
    def test_settlement_from_constructed_texts(self) -> None:
        mapping: dict[OcrRegion, str] = {
            hud_module.SETTLEMENT_WINNER_REGION: "爱愿妖精",
            hud_module.SETTLEMENT_DEAL_REGION: "1,170,000",
            hud_module.SETTLEMENT_ACTUAL_REGION: "628,180",
            hud_module.SETTLEMENT_PROFIT_REGION: "-541,820",
            hud_module.SETTLEMENT_BONUS_REGION: "奖励金获取：0",
            hud_module.ESTIMATE_REGION: "当前估价：628,180",
            hud_module.ASSETS_REGION: "我的资产 227,061,331",
            hud_module.SETTLEMENT_ASSISTANT_REGION: "竞拍帮手：小吱",
        }
        reader: _RegionMapOcrReader = _RegionMapOcrReader(mapping)
        image: Image.Image = Image.new("RGB", (1920, 1080), (0, 0, 0))
        hud: SettlementHudObservation = read_settlement_hud(image, (), reader)
        self.assertEqual(hud.winner_name, "爱愿妖精")
        self.assertEqual(hud.deal_price, 1170000)
        self.assertEqual(hud.actual_value, 628180)
        self.assertEqual(hud.profit_loss, -541820)
        self.assertEqual(hud.bonus, 0)
        self.assertEqual(hud.system_estimate, 628180)
        self.assertEqual(hud.assets, 227061331)
        self.assertIs(hud.assistant, AssistantRole.XIAOZHI)
        self.assertEqual(hud.issues, ())

    def test_settlement_contradiction_is_reported(self) -> None:
        mapping: dict[OcrRegion, str] = {
            hud_module.SETTLEMENT_WINNER_REGION: "真",
            hud_module.SETTLEMENT_DEAL_REGION: "1,234,999",
            hud_module.SETTLEMENT_ACTUAL_REGION: "1,079,903",
            hud_module.SETTLEMENT_PROFIT_REGION: "0",
            hud_module.SETTLEMENT_BONUS_REGION: "奖励金获取：15,509",
            hud_module.ESTIMATE_REGION: "当前估价：1,079,903",
            hud_module.ASSETS_REGION: "我的资产 229,856,812",
            hud_module.SETTLEMENT_ASSISTANT_REGION: "竞拍帮手：黑羽",
        }
        reader: _RegionMapOcrReader = _RegionMapOcrReader(mapping)
        image: Image.Image = Image.new("RGB", (1920, 1080), (0, 0, 0))
        hud: SettlementHudObservation = read_settlement_hud(image, (), reader)
        self.assertEqual(hud.bonus, 15509)
        self.assertIs(hud.assistant, AssistantRole.HEIYU)
        self.assertTrue(any("不一致" in issue for issue in hud.issues))

    @staticmethod
    def _report_tokens() -> tuple[OcrToken, ...]:
        anchors: tuple[int, ...] = (251, 419, 587)
        uids: tuple[str, ...] = (
            "UID:216003401031",
            "UID:215029475034",
            "UID:215087316011",
        )
        built: list[OcrToken] = [token("玩家列表", 112, 42, width=140, height=37)]
        for index, anchor in enumerate(anchors):
            built.append(token("举报", 1640, anchor - 21, width=66, height=42))
            built.append(token(uids[index], 1251, anchor - 20, width=264, height=40))
        # 技能徽章：第 1 行 473 起、第 2 行 564 起；第 3 行没有徽章。
        built.append(token("慧眼识珍", 473, 230, width=95, height=35))
        built.append(token("盛宴·砺淬", 564, 398, width=105, height=35))
        return tuple(built)

    @staticmethod
    def _report_regions() -> dict[OcrRegion, str]:
        return {
            OcrRegion(300, 206, 453, 286): "入",
            OcrRegion(300, 374, 544, 454): "再睡一觉",
            OcrRegion(300, 542, 620, 622): "愿卿顺遂无忧",
            OcrRegion(165, 261, 230, 321): "59",
            OcrRegion(165, 429, 230, 489): "59",
            OcrRegion(165, 597, 230, 657): "0",
        }

    def test_report_from_constructed_texts(self) -> None:
        reader: _RegionMapOcrReader = _RegionMapOcrReader(self._report_regions())
        image: Image.Image = Image.new("RGB", (1920, 1080), (0, 0, 0))
        hud: ReportHudObservation = read_report_hud(image, self._report_tokens(), reader)
        self.assertEqual(
            [(row.uid, row.name, row.level, row.level_read_ok) for row in hud.rows],
            [
                ("216003401031", "入", 59, True),
                ("215029475034", "再睡一觉", 59, True),
                ("215087316011", "愿卿顺遂无忧", 0, True),
            ],
        )
        self.assertEqual(hud.issues, ())

    def test_report_level_read_failure_is_explicit_not_exit(self) -> None:
        regions: dict[OcrRegion, str] = self._report_regions()
        # 第 3 行等级的三个候选框全部拿掉：level 只能填 0，但必须 level_read_ok=False。
        regions.pop(OcrRegion(165, 597, 230, 657), None)
        regions.pop(OcrRegion(160, 600, 240, 660), None)
        regions.pop(OcrRegion(150, 592, 260, 672), None)
        reader: _RegionMapOcrReader = _RegionMapOcrReader(regions)
        image: Image.Image = Image.new("RGB", (1920, 1080), (0, 0, 0))
        hud: ReportHudObservation = read_report_hud(image, self._report_tokens(), reader)
        self.assertEqual(len(hud.rows), 3)
        self.assertEqual(hud.rows[2].level, 0)
        self.assertFalse(hud.rows[2].level_read_ok)
        self.assertTrue(hud.rows[0].level_read_ok)
        self.assertTrue(hud.rows[1].level_read_ok)
        self.assertTrue(any("等级未读到" in issue for issue in hud.issues))

    def test_report_anchor_falls_back_to_uid_when_button_token_missing(self) -> None:
        kept: list[OcrToken] = []
        for item in self._report_tokens():
            if item.text == "举报" and 400 <= item.center_y <= 440:
                continue
            kept.append(item)
        reader: _RegionMapOcrReader = _RegionMapOcrReader(self._report_regions())
        image: Image.Image = Image.new("RGB", (1920, 1080), (0, 0, 0))
        hud: ReportHudObservation = read_report_hud(image, tuple(kept), reader)
        self.assertEqual(len(hud.rows), 3)
        self.assertEqual(hud.rows[1].uid, "215029475034")
        self.assertEqual(hud.rows[1].name, "再睡一觉")
        self.assertTrue(hud.rows[1].level_read_ok)
        self.assertEqual(hud.rows[1].level, 59)

    def test_report_observation_default_read_flag_is_conservative(self) -> None:
        row: ReportRowObservation = ReportRowObservation(
            uid="216003401031", name="入", level=0
        )
        self.assertFalse(row.level_read_ok)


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
