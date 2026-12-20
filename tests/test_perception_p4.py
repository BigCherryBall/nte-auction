"""P4 感知层读出补强测试：无仪器组主页、资产同行关联、出价金额回读、仪器清单。

纯函数/假 OCR 用例 + 真实游戏截图回归（`tests/fixtures/p4_extra/` 与旧 `new_shot/`）。
真实截图测试会真正调用 RapidOCR（约 4s/张），全部只读夹具，不改任何截图。
"""

from __future__ import annotations

import importlib.util
import unittest
from collections.abc import Sequence
from pathlib import Path

from PIL import Image, ImageDraw

from nte_auction.adapter.perception import (
    bid_amount_observation_from_read,
    PerceptionAssemblyError,
    round_observation_from_read,
    setup_observation_from_read,
)
from nte_auction.domain.enums import InstrumentGroup, InstrumentId, PageKind, Venue
from nte_auction.domain.observations import BidAmountObservation, SetupObservation
from nte_auction.models.bidding import AssistantRole
from nte_auction.perception import (
    INSTRUMENT_UI_LABELS,
    BidAmountHudObservation,
    HomeOverlay,
    InstrumentPanelObservation,
    InstrumentPanelRow,
    ReadOnlyInterpreter,
    RoundHudObservation,
    RoundOverlay,
    ScreenRead,
    SetupHudObservation,
    classify_home_overlay,
    classify_page,
    classify_round_overlay,
    instrument_id_from_ui_text,
    read_bid_amount_hud,
    read_instrument_panel_hud,
)
from nte_auction.perception import hud as hud_module
from nte_auction.perception.frame import FrameQuality, FrameSource
from nte_auction.perception.hud import read_setup_hud
from nte_auction.perception.page import PageMatch
from nte_auction.perception.ocr import OcrReader, OcrRegion, OcrToken, RapidOcrReader
from tests.test_perception_adapter import _grid, _read, _round_hud

FIXTURES_DIR: Path = Path(__file__).resolve().parent / "fixtures"
P4_DIR: Path = FIXTURES_DIR / "p4_extra"
NEW_SHOT_DIR: Path = FIXTURES_DIR / "new_shot"
NEW_SHOT_CROP: tuple[int, int, int, int] = (1, 31, 1921, 1111)

_EMPTY_IMAGE: Image.Image = Image.new("RGB", (1920, 1080), (0, 0, 0))
_UI_TEXT_BY_ID: dict[InstrumentId, str] = {
    instrument_id: text for text, instrument_id in INSTRUMENT_UI_LABELS.items()
}


# ---------------------------------------------------------------------------
# 通用构造器 / 假 OCR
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


class _EmptyOcrReader(OcrReader):
    """所有区域都读不到的假读取器（验证全图 token 路径不依赖 rec-only）。"""

    def read_image(self, image: Image.Image) -> tuple[OcrToken, ...]:
        return ()

    def read_region(self, image: Image.Image, region: OcrRegion) -> str:
        return ""


class _RegionMapOcrReader(OcrReader):
    """按 OcrRegion 精确返回预设文本的假读取器。"""

    regions: dict[OcrRegion, str]

    def __init__(self, regions: dict[OcrRegion, str]) -> None:
        self.regions = regions

    def read_image(self, image: Image.Image) -> tuple[OcrToken, ...]:
        return ()

    def read_region(self, image: Image.Image, region: OcrRegion) -> str:
        return self.regions.get(region, "")


def _group_ui_texts(group: InstrumentGroup) -> tuple[str, ...]:
    texts: list[str] = []
    for instrument_id in group.instruments:
        texts.append(_UI_TEXT_BY_ID[instrument_id])
    return tuple(texts)


def _panel_tokens(
    group_title: str,
    row_texts: Sequence[str],
    *,
    used_rows: Sequence[int] = (),
    can_refill: bool = False,
    extra: Sequence[OcrToken] = (),
) -> tuple[OcrToken, ...]:
    """构造仪器组弹层 token：顶部选中组 + 右侧清单行（可选同行「已使用」）。"""
    tokens: list[OcrToken] = [
        token("仪器组合", 83, 137),
        token("内含下列仪器", 511, 235),
        token(group_title, 83, 242),
    ]
    row_index: int = 0
    for row_text in row_texts:
        row_y: int = 299 + row_index * 100
        tokens.append(token(row_text, 611, row_y))
        if row_index in used_rows:
            tokens.append(token("已使用", 991, row_y - 10, height=26))
        row_index += 1
    if can_refill:
        tokens.append(token("一键补全", 675, 944))
    tokens.extend(extra)
    return tuple(tokens)


def _panel_image(row_count: int, used_rows: Sequence[int] = ()) -> Image.Image:
    """合成仪器面板图：亮背景 + 已使用行的深色徽标区，供像素/OCR 交叉验证。"""
    image: Image.Image = Image.new("RGB", (1920, 1080), (176, 176, 176))
    draw: ImageDraw.ImageDraw = ImageDraw.Draw(image)
    for row_index in range(row_count):
        if row_index not in used_rows:
            continue
        center_y: int = 299 + row_index * 100 + 12
        draw.rectangle(
            (960, center_y - 36, 1064, center_y + 3), fill=(60, 60, 60)
        )
    return image


def _bid_entry_tokens(extra: Sequence[OcrToken] = ()) -> tuple[OcrToken, ...]:
    """构造出价输入层 token：回合号 + 出价提示 + 推荐参考（不在输入框区域）。"""
    tokens: list[OcrToken] = [
        token("竞拍第1回合", 838, 165),
        token("请输入你愿意出的价格", 1202, 614),
        token("推荐出价参考：150,000", 1203, 649),
        token("确认出价", 1259, 938),
    ]
    tokens.extend(extra)
    return tuple(tokens)


def _home_tokens(
    row_tokens: Sequence[OcrToken],
    *,
    placeholder: bool = True,
) -> tuple[OcrToken, ...]:
    """构造主页 token：开始匹配 / 当前海贝场 / 小吱 / 占位文案 + 自定义资产行。"""
    tokens: list[OcrToken] = [
        token("开始匹配", 1601, 975),
        token("当前：海贝场", 1276, 605),
        token("小吱", 1705, 891),
    ]
    if placeholder:
        tokens.append(token("请选择仪器组合", 1317, 886))
    tokens.extend(row_tokens)
    return tuple(tokens)


# ---------------------------------------------------------------------------
# 主页/回合弹层分类与 UI 映射
# ---------------------------------------------------------------------------


class OverlayAndMappingTests(unittest.TestCase):
    def test_home_placeholder_is_not_instrument_group_overlay(self) -> None:
        tokens: tuple[OcrToken, ...] = (
            token("请选择仪器组合", 1317, 886),
            token("开始匹配", 1601, 975),
            token("当前：海贝场", 1276, 605),
        )
        self.assertIs(classify_home_overlay(tokens), HomeOverlay.NONE)
        self.assertIs(classify_page(tokens).page, PageKind.AUCTION_HOME)

    def test_instrument_group_overlay_needs_strong_evidence(self) -> None:
        self.assertIs(
            classify_home_overlay(
                page_tokens("仪器组合", "内含下列仪器", "一键补全")
            ),
            HomeOverlay.INSTRUMENT_GROUP,
        )
        # 「仪器组合」标题 + 已使用/剩余等弹层元素也算强证据。
        self.assertIs(
            classify_home_overlay(page_tokens("仪器组合", "已使用", "剩余：1")),
            HomeOverlay.INSTRUMENT_GROUP,
        )
        # 确认弹层仍判 REFILL_CONFIRM/START_CONFIRM，不被「一键补全」带偏。
        self.assertIs(
            classify_home_overlay(page_tokens("是否消耗5,000金贝铢一键补全？")),
            HomeOverlay.REFILL_CONFIRM,
        )
        self.assertIs(
            classify_home_overlay(
                page_tokens("匹配成功后将扣除入场费20,000，是否继续？")
            ),
            HomeOverlay.START_CONFIRM,
        )

    def test_round_instrument_list_overlay_precedes_bid_entry(self) -> None:
        instrument_list: tuple[OcrToken, ...] = page_tokens(
            "竞拍第1回合", "仪器列表", "使用"
        )
        self.assertIs(
            classify_round_overlay(instrument_list), RoundOverlay.INSTRUMENT_LIST
        )
        bid_entry: tuple[OcrToken, ...] = page_tokens(
            "竞拍第1回合", "确认出价", "请输入你愿意出的价格"
        )
        self.assertIs(classify_round_overlay(bid_entry), RoundOverlay.BID_ENTRY)
        # 两个弹层的文字同时出现时，仪器列表优先（互斥，不混淆）。
        both: tuple[OcrToken, ...] = page_tokens(
            "竞拍第1回合", "仪器列表", "确认出价", "请输入你愿意出的价格"
        )
        self.assertIs(classify_round_overlay(both), RoundOverlay.INSTRUMENT_LIST)
        self.assertIs(
            classify_round_overlay(page_tokens("竞拍第2回合", "出价")),
            RoundOverlay.NONE,
        )

    def test_instrument_ui_mapping_matches_group_orders(self) -> None:
        expected: dict[InstrumentGroup, tuple[str, ...]] = {
            InstrumentGroup.GENERAL_BASIC: (
                "微型品鉴仪器",
                "微型尺寸仪器",
                "微型鉴定仪器",
            ),
            InstrumentGroup.GENERAL_ADVANCED: (
                "大型品鉴仪器",
                "大型尺寸仪器",
                "大型鉴定仪器",
                "金品估值仪器",
                "金品占格仪器",
                "二格均价仪器",
            ),
            InstrumentGroup.APPRAISAL_ADVANCED: (
                "大型品鉴仪器",
                "大型尺寸仪器",
                "大型鉴定仪器",
                "紫品计数仪器",
                "金品均价仪器",
                "特殊品鉴仪器",
            ),
            InstrumentGroup.SUPER_APPRAISAL: (
                "特殊鉴定仪器",
                "超级品鉴仪器",
                "超级尺寸仪器",
                "超级鉴定仪器",
                "金品计数仪器",
            ),
            InstrumentGroup.SUPER_VALUATION: (
                "特殊估值仪器",
                "超级品鉴仪器",
                "超级尺寸仪器",
                "超级鉴定仪器",
                "金品计数仪器",
            ),
            InstrumentGroup.SUPREME: (
                "至尊鉴定仪器",
                "超级品鉴仪器",
                "超级尺寸仪器",
                "超级鉴定仪器",
                "九格均价仪器",
            ),
        }
        self.assertEqual(len(INSTRUMENT_UI_LABELS), len(InstrumentId))
        self.assertEqual(set(expected), set(InstrumentGroup))
        for group, ui_texts in expected.items():
            with self.subTest(group=group):
                mapped: list[InstrumentId | None] = []
                for text in ui_texts:
                    mapped.append(instrument_id_from_ui_text(text))
                self.assertEqual(tuple(mapped), group.instruments)
        self.assertEqual(_group_ui_texts(InstrumentGroup.SUPREME), expected[InstrumentGroup.SUPREME])
        # 不在 20 种官方仪器内的旧名称/未知文案不硬映射：
        for unknown in ("金色总额", "金色均价", "2格均价", "9格均价", "神秘仪器", ""):
            with self.subTest(unknown=unknown):
                self.assertIsNone(instrument_id_from_ui_text(unknown))

    def test_domain_enum_values_match_official_ui_labels(self) -> None:
        # 2026-12-20 清单更新后，领域枚举值就是完整官方 UI 文案。
        self.assertEqual(InstrumentId.GOLD_TOTAL.value, "金品估值仪器")
        self.assertEqual(InstrumentId.GOLD_AVERAGE.value, "金品均价仪器")
        self.assertEqual(InstrumentId.TWO_CELL_AVERAGE.value, "二格均价仪器")
        self.assertEqual(InstrumentId.NINE_CELL_AVERAGE.value, "九格均价仪器")
        self.assertEqual(InstrumentId.SPECIAL_VALUATION.value, "特殊估值仪器")
        self.assertEqual(InstrumentId.MICRO_APPRAISAL.value, "微型品鉴仪器")
        self.assertIs(
            instrument_id_from_ui_text("金品估值仪器"), InstrumentId.GOLD_TOTAL
        )
        self.assertIs(
            instrument_id_from_ui_text("金品均价仪器"), InstrumentId.GOLD_AVERAGE
        )
        self.assertIs(
            instrument_id_from_ui_text("二格均价仪器"), InstrumentId.TWO_CELL_AVERAGE
        )
        self.assertIs(
            instrument_id_from_ui_text("2格均价仪器"), InstrumentId.TWO_CELL_AVERAGE
        )
        self.assertIs(
            instrument_id_from_ui_text("九格均价仪器"), InstrumentId.NINE_CELL_AVERAGE
        )


# ---------------------------------------------------------------------------
# 资产同行关联（真实主界面 低保金 夹在标签与金额之间）
# ---------------------------------------------------------------------------


class AssetSameRowTests(unittest.TestCase):
    def test_same_row_read_skips_interleaved_decoy_tokens(self) -> None:
        # token 输入顺序故意打乱（金额在最前），且标签与金额之间夹着
        # 低保金 / 推荐出价参考；另外在别的行放推荐价与可输入范围作干扰。
        row_tokens: tuple[OcrToken, ...] = (
            token("221,846,547", 1600, 46),
            token("推荐出价参考：150,000", 1280, 44),
            token("低保金", 1200, 44),
            token("我的资产", 1070, 43),
            token("可输入范围0~221,854,249", 1161, 759),
            token("150,000", 1203, 649),
        )
        tokens: tuple[OcrToken, ...] = _home_tokens(row_tokens)
        hud: SetupHudObservation = read_setup_hud(_EMPTY_IMAGE, tokens, _EmptyOcrReader())
        self.assertIs(hud.overlay, HomeOverlay.NONE)
        self.assertIs(hud.venue, Venue.SEA_SHELL)
        self.assertIs(hud.assistant, AssistantRole.XIAOZHI)
        self.assertIsNone(hud.instrument_group)
        self.assertTrue(hud.instrument_group_absent_confirmed)
        self.assertIsNone(hud.instrument_panel)
        self.assertEqual(hud.assets, 221846547)
        self.assertEqual(hud.issues, ())

    def test_inline_label_and_amount_single_token_still_works(self) -> None:
        for text in ("我的资产 221,846,547", "我的资产：221,846,547"):
            with self.subTest(text=text):
                tokens: tuple[OcrToken, ...] = _home_tokens((token(text, 1070, 43),))
                hud: SetupHudObservation = read_setup_hud(
                    _EMPTY_IMAGE, tokens, _EmptyOcrReader()
                )
                self.assertEqual(hud.assets, 221846547)
                self.assertEqual(hud.issues, ())

    def test_decoys_without_same_row_amount_do_not_become_assets(self) -> None:
        row_tokens: tuple[OcrToken, ...] = (
            token("我的资产", 1070, 43),
            token("低保金", 1200, 44),
            token("推荐出价参考：150,000", 1280, 44),
            token("150,000", 1203, 649),
            token("221,854,249", 1161, 759),
            token("可输入范围0~221,854,249", 1161, 780),
        )
        tokens: tuple[OcrToken, ...] = _home_tokens(row_tokens)
        hud: SetupHudObservation = read_setup_hud(_EMPTY_IMAGE, tokens, _EmptyOcrReader())
        self.assertEqual(hud.assets, 0)
        self.assertIn("assets: 未读到", hud.issues)
        self.assertNotEqual(hud.assets, 150000)
        self.assertNotEqual(hud.assets, 221854249)

    def test_rec_only_fallback_is_kept(self) -> None:
        reader: _RegionMapOcrReader = _RegionMapOcrReader(
            {hud_module.SETUP_ASSETS_REGIONS[0]: "我的资产 221,846,547"}
        )
        tokens: tuple[OcrToken, ...] = _home_tokens(())
        hud: SetupHudObservation = read_setup_hud(_EMPTY_IMAGE, tokens, reader)
        self.assertEqual(hud.assets, 221846547)
        self.assertEqual(hud.issues, ())

    def test_missing_placeholder_is_unread_not_confirmed_absent(self) -> None:
        tokens: tuple[OcrToken, ...] = _home_tokens((), placeholder=False)
        hud: SetupHudObservation = read_setup_hud(_EMPTY_IMAGE, tokens, _EmptyOcrReader())
        self.assertIs(hud.overlay, HomeOverlay.NONE)
        self.assertIsNone(hud.instrument_group)
        self.assertFalse(hud.instrument_group_absent_confirmed)
        self.assertIn("instrument_group: 未读到", hud.issues)


# ---------------------------------------------------------------------------
# 仪器清单观测（假 OCR / 构造 token）
# ---------------------------------------------------------------------------


class InstrumentPanelSyntheticTests(unittest.TestCase):
    def test_complete_panel_reports_all_unused_in_group_order(self) -> None:
        for can_refill in (True, False):
            with self.subTest(can_refill=can_refill):
                tokens: tuple[OcrToken, ...] = _panel_tokens(
                    "至尊仪器组",
                    _group_ui_texts(InstrumentGroup.SUPREME),
                    can_refill=can_refill,
                )
                panel: InstrumentPanelObservation = read_instrument_panel_hud(
                    _panel_image(5), tokens, _EmptyOcrReader()
                )
                self.assertIs(panel.group, InstrumentGroup.SUPREME)
                self.assertEqual(panel.group_text, "至尊仪器组")
                self.assertTrue(panel.complete)
                self.assertEqual(panel.can_refill, can_refill)
                self.assertEqual(panel.issues, ())
                self.assertEqual(
                    panel.available_instrument_ids,
                    InstrumentGroup.SUPREME.instruments,
                )
                self.assertEqual(
                    [row.instrument_id for row in panel.rows],
                    list(InstrumentGroup.SUPREME.instruments),
                )
                self.assertEqual([row.used for row in panel.rows], [False] * 5)

    def test_used_tags_are_attributed_to_same_row_only(self) -> None:
        tokens: tuple[OcrToken, ...] = _panel_tokens(
            "高级泛用仪器组",
            _group_ui_texts(InstrumentGroup.GENERAL_ADVANCED),
            used_rows=(0, 4),
            can_refill=True,
        )
        panel: InstrumentPanelObservation = read_instrument_panel_hud(
            _panel_image(6, (0, 4)), tokens, _EmptyOcrReader()
        )
        self.assertTrue(panel.complete)
        self.assertEqual(
            [row.used for row in panel.rows],
            [True, False, False, False, True, False],
        )
        expected: tuple[InstrumentId, ...] = (
            InstrumentId.LARGE_SIZE,
            InstrumentId.LARGE_IDENTIFY,
            InstrumentId.GOLD_TOTAL,
            InstrumentId.TWO_CELL_AVERAGE,
        )
        self.assertEqual(panel.available_instrument_ids, expected)

    def test_missing_used_ocr_tags_are_recovered_by_badge_pixels(self) -> None:
        # OCR 漏掉两行“已使用”文字，但像素徽标仍在：不能把它们当可用。
        tokens: tuple[OcrToken, ...] = _panel_tokens(
            "至尊仪器组",
            _group_ui_texts(InstrumentGroup.SUPREME),
            used_rows=(),
            can_refill=True,
        )
        panel: InstrumentPanelObservation = read_instrument_panel_hud(
            _panel_image(5, (1, 3)), tokens, _EmptyOcrReader()
        )
        self.assertTrue(panel.complete)
        self.assertEqual(
            [row.used for row in panel.rows],
            [False, True, False, True, False],
        )
        self.assertEqual(
            panel.available_instrument_ids,
            (
                InstrumentId.SUPREME_IDENTIFY,
                InstrumentId.SUPER_SIZE,
                InstrumentId.NINE_CELL_AVERAGE,
            ),
        )
        self.assertEqual(panel.issues, ())

    def test_ocr_used_tag_without_dark_badge_is_conflict_not_unused(self) -> None:
        tokens: tuple[OcrToken, ...] = _panel_tokens(
            "至尊仪器组",
            _group_ui_texts(InstrumentGroup.SUPREME),
            used_rows=(0,),
            can_refill=True,
        )
        panel: InstrumentPanelObservation = read_instrument_panel_hud(
            _panel_image(5, ()), tokens, _EmptyOcrReader()
        )
        self.assertFalse(panel.complete)
        self.assertEqual(panel.available_instrument_ids, ())
        self.assertTrue(panel.rows[0].used)
        self.assertTrue(any("矛盾" in issue for issue in panel.issues))

    def test_all_used_group_is_complete_with_empty_available(self) -> None:
        used_rows: tuple[int, ...] = (0, 1, 2, 3, 4)
        tokens: tuple[OcrToken, ...] = _panel_tokens(
            "至尊仪器组",
            _group_ui_texts(InstrumentGroup.SUPREME),
            used_rows=used_rows,
            can_refill=True,
        )
        panel: InstrumentPanelObservation = read_instrument_panel_hud(
            _panel_image(5, used_rows), tokens, _EmptyOcrReader()
        )
        self.assertTrue(panel.complete)
        self.assertEqual(panel.issues, ())
        self.assertEqual(panel.available_instrument_ids, ())
        self.assertEqual([row.used for row in panel.rows], [True] * 5)
        self.assertTrue(panel.can_refill)

    def test_unreadable_badge_pixels_fail_closed(self) -> None:
        tokens: tuple[OcrToken, ...] = _panel_tokens(
            "至尊仪器组",
            _group_ui_texts(InstrumentGroup.SUPREME),
        )
        # 中灰（既非暗徽标也非亮背景）不能证明该行未使用。
        image: Image.Image = Image.new("RGB", (1920, 1080), (135, 135, 135))
        panel: InstrumentPanelObservation = read_instrument_panel_hud(
            image, tokens, _EmptyOcrReader()
        )
        self.assertFalse(panel.complete)
        self.assertEqual(panel.available_instrument_ids, ())
        self.assertTrue(any("无法由像素/OCR 确认" in issue for issue in panel.issues))

    def test_orphan_used_tag_fails_closed(self) -> None:
        orphan_tag: OcrToken = token("已使用", 991, 350)
        tokens: tuple[OcrToken, ...] = _panel_tokens(
            "至尊仪器组",
            _group_ui_texts(InstrumentGroup.SUPREME),
            extra=(orphan_tag,),
        )
        panel: InstrumentPanelObservation = read_instrument_panel_hud(
            _panel_image(5), tokens, _EmptyOcrReader()
        )
        self.assertIs(panel.group, InstrumentGroup.SUPREME)
        self.assertFalse(panel.complete)
        self.assertEqual(panel.available_instrument_ids, ())
        self.assertTrue(any("无法归属" in issue for issue in panel.issues))
        self.assertEqual([row.used for row in panel.rows], [False] * 5)

    def test_missing_row_fails_closed_without_guessing(self) -> None:
        texts: tuple[str, ...] = _group_ui_texts(InstrumentGroup.SUPREME)
        partial_texts: tuple[str, ...] = texts[:2] + texts[3:]
        tokens: tuple[OcrToken, ...] = _panel_tokens(
            "至尊仪器组", partial_texts, can_refill=True
        )
        panel: InstrumentPanelObservation = read_instrument_panel_hud(
            _panel_image(4), tokens, _EmptyOcrReader()
        )
        self.assertIs(panel.group, InstrumentGroup.SUPREME)
        self.assertEqual(len(panel.rows), 4)
        self.assertFalse(panel.complete)
        self.assertEqual(panel.available_instrument_ids, ())
        self.assertTrue(any("4/5" in issue for issue in panel.issues))

    def test_unknown_row_or_wrong_order_fails_closed(self) -> None:
        texts: tuple[str, ...] = _group_ui_texts(InstrumentGroup.SUPREME)
        unknown_texts: tuple[str, ...] = texts[:2] + ("神秘仪器",) + texts[3:]
        unknown_tokens: tuple[OcrToken, ...] = _panel_tokens(
            "至尊仪器组", unknown_texts
        )
        unknown_panel: InstrumentPanelObservation = read_instrument_panel_hud(
            _panel_image(5), unknown_tokens, _EmptyOcrReader()
        )
        self.assertFalse(unknown_panel.complete)
        self.assertEqual(unknown_panel.available_instrument_ids, ())
        self.assertIsNone(unknown_panel.rows[2].instrument_id)
        self.assertTrue(any("神秘仪器" in issue for issue in unknown_panel.issues))

        swapped_texts: tuple[str, ...] = (texts[1], texts[0], texts[2], texts[3], texts[4])
        swapped_tokens: tuple[OcrToken, ...] = _panel_tokens(
            "至尊仪器组", swapped_texts
        )
        swapped_panel: InstrumentPanelObservation = read_instrument_panel_hud(
            _panel_image(5), swapped_tokens, _EmptyOcrReader()
        )
        self.assertFalse(swapped_panel.complete)
        self.assertEqual(swapped_panel.available_instrument_ids, ())
        self.assertTrue(any("顺序" in issue for issue in swapped_panel.issues))

    def test_unsupported_old_group_preview_stays_unmapped(self) -> None:
        tokens: tuple[OcrToken, ...] = _panel_tokens(
            "中级价值仪器组",
            ("小型品鉴仪器", "小型尺寸仪器", "小型鉴定仪器", "紫品估值仪器"),
        )
        panel: InstrumentPanelObservation = read_instrument_panel_hud(
            _panel_image(4), tokens, _EmptyOcrReader()
        )
        self.assertIsNone(panel.group)
        self.assertEqual(panel.group_text, "中级价值仪器组")
        self.assertFalse(panel.complete)
        self.assertFalse(panel.can_refill)
        self.assertEqual(panel.available_instrument_ids, ())
        self.assertEqual(
            [row.text for row in panel.rows],
            ["小型品鉴仪器", "小型尺寸仪器", "小型鉴定仪器", "紫品估值仪器"],
        )
        for row in panel.rows:
            self.assertIsNone(row.instrument_id)
            self.assertFalse(row.used)
        self.assertTrue(any("中级价值仪器组" in issue for issue in panel.issues))

    def test_non_panel_context_fails_closed(self) -> None:
        home_tokens: tuple[OcrToken, ...] = page_tokens(
            "开始匹配", "当前：海珠场", "我的资产"
        )
        round_tokens: tuple[OcrToken, ...] = page_tokens("竞拍第1回合", "仪器列表")
        for tokens in (home_tokens, round_tokens):
            with self.subTest(tokens=tokens):
                panel: InstrumentPanelObservation = read_instrument_panel_hud(
                    _EMPTY_IMAGE, tokens, _EmptyOcrReader()
                )
                self.assertIsNone(panel.group)
                self.assertEqual(panel.rows, ())
                self.assertFalse(panel.complete)
                self.assertFalse(panel.can_refill)
                self.assertEqual(panel.available_instrument_ids, ())
                self.assertTrue(panel.issues)

    def test_observation_rejects_available_when_incomplete(self) -> None:
        with self.assertRaises(ValueError):
            InstrumentPanelObservation(
                group=None,
                rows=(),
                available_instrument_ids=(InstrumentId.SUPREME_IDENTIFY,),
                complete=False,
                can_refill=False,
            )
        with self.assertRaises(ValueError):
            InstrumentPanelObservation(
                group=None,
                rows=(),
                available_instrument_ids=(),
                complete=True,
                can_refill=False,
            )
        row: InstrumentPanelRow = InstrumentPanelRow(
            instrument_id=None, text="微型品鉴仪器", used=False
        )
        self.assertFalse(row.used)


# ---------------------------------------------------------------------------
# 出价金额回读（假 OCR / 构造 token）
# ---------------------------------------------------------------------------


class BidAmountSyntheticTests(unittest.TestCase):
    def test_exact_amount_accepted_and_abbreviation_ignored(self) -> None:
        tokens: tuple[OcrToken, ...] = _bid_entry_tokens(
            (token("123,456", 1241, 754), token("123.46K", 1265, 806))
        )
        obs: BidAmountHudObservation = read_bid_amount_hud(
            _EMPTY_IMAGE, tokens, _EmptyOcrReader()
        )
        self.assertIs(obs.page, PageKind.AUCTION_ROUND)
        self.assertEqual(obs.round_no, 1)
        self.assertTrue(obs.read_ok)
        self.assertFalse(obs.empty)
        self.assertEqual(obs.amount, 123456)
        self.assertEqual(obs.issues, ())
        self.assertNotEqual(obs.amount, 123460)

        plain: BidAmountHudObservation = read_bid_amount_hud(
            _EMPTY_IMAGE,
            _bid_entry_tokens((token("123456", 1241, 754),)),
            _EmptyOcrReader(),
        )
        self.assertEqual(plain.amount, 123456)
        self.assertTrue(plain.read_ok)

    def test_entered_zero_is_read_ok_but_not_empty(self) -> None:
        obs: BidAmountHudObservation = read_bid_amount_hud(
            _EMPTY_IMAGE,
            _bid_entry_tokens((token("0", 1241, 754),)),
            _EmptyOcrReader(),
        )
        self.assertTrue(obs.read_ok)
        self.assertFalse(obs.empty)
        self.assertEqual(obs.amount, 0)
        self.assertEqual(obs.issues, ())

    def test_range_hint_is_legal_empty_input_not_range_number(self) -> None:
        obs: BidAmountHudObservation = read_bid_amount_hud(
            _EMPTY_IMAGE,
            _bid_entry_tokens((token("可输入范围0~221,854,249", 1161, 759),)),
            _EmptyOcrReader(),
        )
        self.assertIs(obs.page, PageKind.AUCTION_ROUND)
        self.assertEqual(obs.round_no, 1)
        self.assertTrue(obs.read_ok)
        self.assertTrue(obs.empty)
        self.assertEqual(obs.amount, 0)
        self.assertEqual(obs.issues, ())
        self.assertNotEqual(obs.amount, 221854249)

    def test_malformed_amounts_are_rejected(self) -> None:
        malformed: tuple[str, ...] = (
            "12,34,56",
            "123,4567",
            "12.34",
            "1,23,456",
            "123,45",
            "0123",
            "-123",
            "123,456.0",
            "123.46.7K",
            "推荐出价参考：150,000",
        )
        for text in malformed:
            with self.subTest(text=text):
                obs: BidAmountHudObservation = read_bid_amount_hud(
                    _EMPTY_IMAGE,
                    _bid_entry_tokens((token(text, 1241, 754),)),
                    _EmptyOcrReader(),
                )
                self.assertFalse(obs.read_ok)
                self.assertFalse(obs.empty)
                self.assertEqual(obs.amount, 0)
                self.assertTrue(obs.issues)

    def test_abbreviation_alone_is_not_an_exact_amount(self) -> None:
        obs: BidAmountHudObservation = read_bid_amount_hud(
            _EMPTY_IMAGE,
            _bid_entry_tokens((token("123.46K", 1265, 806),)),
            _EmptyOcrReader(),
        )
        self.assertFalse(obs.read_ok)
        self.assertFalse(obs.empty)
        self.assertEqual(obs.amount, 0)
        self.assertTrue(any("缩写" in issue for issue in obs.issues))

    def test_multiple_or_conflicting_candidates_are_rejected(self) -> None:
        cases: dict[str, tuple[OcrToken, ...]] = {
            "two_exact": (token("123,456", 1241, 754), token("200,000", 1241, 790)),
            "exact_and_range": (
                token("123,456", 1241, 754),
                token("可输入范围0~221,854,249", 1161, 759),
            ),
            "exact_and_malformed": (token("123,456", 1241, 754), token("12.34", 1241, 790)),
            "range_and_abbreviation": (
                token("可输入范围0~221,854,249", 1161, 759),
                token("123.46K", 1265, 806),
            ),
            "range_with_extra_amount": (
                token("可输入范围0~221,854,249 123,456", 1161, 759),
            ),
        }
        for name, extras in cases.items():
            with self.subTest(name=name):
                obs: BidAmountHudObservation = read_bid_amount_hud(
                    _EMPTY_IMAGE, _bid_entry_tokens(extras), _EmptyOcrReader()
                )
                self.assertFalse(obs.read_ok)
                self.assertFalse(obs.empty)
                self.assertEqual(obs.amount, 0)
                self.assertTrue(obs.issues)

    def test_recommended_price_is_not_used_as_amount(self) -> None:
        # 推荐出价参考行在输入框区域上方，不得被读成输入金额或空输入。
        obs: BidAmountHudObservation = read_bid_amount_hud(
            _EMPTY_IMAGE, _bid_entry_tokens(), _EmptyOcrReader()
        )
        self.assertFalse(obs.read_ok)
        self.assertFalse(obs.empty)
        self.assertEqual(obs.amount, 0)
        self.assertTrue(obs.issues)
        # 即使带标签的推荐文本被 OCR 框进区域，也按畸形候选拒绝。
        inside: BidAmountHudObservation = read_bid_amount_hud(
            _EMPTY_IMAGE,
            _bid_entry_tokens((token("推荐出价参考：150,000", 1203, 754),)),
            _EmptyOcrReader(),
        )
        self.assertFalse(inside.read_ok)
        self.assertEqual(inside.amount, 0)

    def test_wrong_page_or_overlay_is_not_read_ok(self) -> None:
        bid_prompts: tuple[OcrToken, ...] = (
            token("请输入你愿意出的价格", 1202, 614),
            token("确认出价", 1259, 938),
            token("123,456", 1241, 754),
        )
        home_tokens: tuple[OcrToken, ...] = _home_tokens(bid_prompts)
        home_obs: BidAmountHudObservation = read_bid_amount_hud(
            _EMPTY_IMAGE, home_tokens, _EmptyOcrReader()
        )
        self.assertIs(home_obs.page, PageKind.AUCTION_HOME)
        self.assertEqual(home_obs.round_no, 0)
        self.assertFalse(home_obs.read_ok)
        self.assertFalse(home_obs.empty)
        self.assertEqual(home_obs.amount, 0)

        unknown_obs: BidAmountHudObservation = read_bid_amount_hud(
            _EMPTY_IMAGE, tuple(bid_prompts), _EmptyOcrReader()
        )
        self.assertIs(unknown_obs.page, PageKind.UNKNOWN)
        self.assertEqual(unknown_obs.round_no, 0)
        self.assertFalse(unknown_obs.read_ok)
        self.assertEqual(unknown_obs.amount, 0)

        no_overlay: BidAmountHudObservation = read_bid_amount_hud(
            _EMPTY_IMAGE,
            (token("竞拍第1回合", 838, 165), token("123,456", 1241, 754)),
            _EmptyOcrReader(),
        )
        self.assertIs(no_overlay.page, PageKind.AUCTION_ROUND)
        self.assertEqual(no_overlay.round_no, 1)
        self.assertFalse(no_overlay.read_ok)
        self.assertFalse(no_overlay.empty)
        self.assertEqual(no_overlay.amount, 0)

        list_overlay: BidAmountHudObservation = read_bid_amount_hud(
            _EMPTY_IMAGE,
            (
                token("竞拍第1回合", 838, 165),
                token("仪器列表", 82, 138),
                token("请输入你愿意出的价格", 1202, 614),
                token("确认出价", 1259, 938),
                token("123,456", 1241, 754),
            ),
            _EmptyOcrReader(),
        )
        self.assertIs(list_overlay.page, PageKind.AUCTION_ROUND)
        self.assertEqual(list_overlay.round_no, 1)
        self.assertFalse(list_overlay.read_ok)
        self.assertEqual(list_overlay.amount, 0)
        self.assertTrue(any("overlay" in issue for issue in list_overlay.issues))

    def test_rec_only_fallback_reads_exact_empty_and_rejects_bad(self) -> None:
        exact_reader: _RegionMapOcrReader = _RegionMapOcrReader(
            {hud_module.BID_AMOUNT_REC_REGION: "123,456"}
        )
        exact: BidAmountHudObservation = read_bid_amount_hud(
            _EMPTY_IMAGE, _bid_entry_tokens(), exact_reader
        )
        self.assertTrue(exact.read_ok)
        self.assertEqual(exact.amount, 123456)
        self.assertFalse(exact.empty)

        empty_reader: _RegionMapOcrReader = _RegionMapOcrReader(
            {hud_module.BID_AMOUNT_REC_REGION: "可输入范围0~221,854,249"}
        )
        empty: BidAmountHudObservation = read_bid_amount_hud(
            _EMPTY_IMAGE, _bid_entry_tokens(), empty_reader
        )
        self.assertTrue(empty.read_ok)
        self.assertTrue(empty.empty)
        self.assertEqual(empty.amount, 0)

        for bad_text in (
            "可输入范围0~221,854,249 12.34",
            "可输入范围0~221,854,249 123,456",
        ):
            with self.subTest(bad_text=bad_text):
                polluted_reader: _RegionMapOcrReader = _RegionMapOcrReader(
                    {hud_module.BID_AMOUNT_REC_REGION: bad_text}
                )
                polluted: BidAmountHudObservation = read_bid_amount_hud(
                    _EMPTY_IMAGE, _bid_entry_tokens(), polluted_reader
                )
                self.assertFalse(polluted.read_ok)
                self.assertFalse(polluted.empty)
                self.assertEqual(polluted.amount, 0)
                self.assertTrue(polluted.issues)

        bad_reader: _RegionMapOcrReader = _RegionMapOcrReader(
            {hud_module.BID_AMOUNT_REC_REGION: "12.34"}
        )
        bad: BidAmountHudObservation = read_bid_amount_hud(
            _EMPTY_IMAGE, _bid_entry_tokens(), bad_reader
        )
        self.assertFalse(bad.read_ok)
        self.assertEqual(bad.amount, 0)
        self.assertTrue(bad.issues)

        nothing: BidAmountHudObservation = read_bid_amount_hud(
            _EMPTY_IMAGE, _bid_entry_tokens(), _EmptyOcrReader()
        )
        self.assertFalse(nothing.read_ok)
        self.assertFalse(nothing.empty)
        self.assertEqual(nothing.amount, 0)

    def test_invalid_amount_observation_invariants(self) -> None:
        with self.assertRaises(ValueError):
            BidAmountHudObservation(
                page=PageKind.AUCTION_ROUND,
                round_no=1,
                amount=0,
                read_ok=False,
                empty=True,
            )
        with self.assertRaises(ValueError):
            BidAmountHudObservation(
                page=PageKind.AUCTION_ROUND,
                round_no=1,
                amount=5,
                read_ok=False,
                empty=False,
            )
        with self.assertRaises(ValueError):
            BidAmountHudObservation(
                page=PageKind.AUCTION_ROUND,
                round_no=0,
                amount=0,
                read_ok=False,
                empty=False,
            )


# ---------------------------------------------------------------------------
# 公共字段向后兼容 / 适配器拒绝语义
# ---------------------------------------------------------------------------


class PublicApiCompatibilityTests(unittest.TestCase):
    def test_new_fields_have_backward_compatible_defaults(self) -> None:
        read = ScreenRead(
            page=classify_page(page_tokens("开始匹配")),
            tokens=(),
        )
        self.assertIsNone(read.bid_amount_hud)
        setup = SetupHudObservation(
            overlay=HomeOverlay.NONE,
            venue=Venue.PEARL,
            assistant=AssistantRole.XIAOZHI,
            instrument_group=InstrumentGroup.SUPREME,
            assets=1_000_000,
        )
        self.assertFalse(setup.instrument_group_absent_confirmed)
        self.assertIsNone(setup.instrument_panel)
        self.assertEqual(setup.issues, ())

    def test_adapter_still_rejects_instrument_list_overlay(self) -> None:
        read: ScreenRead = _read(
            round_hud=_round_hud(overlay=RoundOverlay.INSTRUMENT_LIST)
        )
        with self.assertRaisesRegex(PerceptionAssemblyError, "弹层"):
            round_observation_from_read(read, _grid())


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


class SetupObservationAdaptationTests(unittest.TestCase):
    """P4 主页「未装备仪器组」→ 领域 SetupObservation 的可空组语义。"""

    def _setup_read(
        self,
        *,
        confirmed_absent: bool,
        overlay: HomeOverlay = HomeOverlay.NONE,
    ) -> ScreenRead:
        hud = SetupHudObservation(
            overlay=overlay,
            venue=Venue.PEARL,
            assistant=AssistantRole.XIAOZHI,
            instrument_group=None,
            assets=221_846_547,
            issues=(),
            instrument_group_absent_confirmed=confirmed_absent,
        )
        return _read(PageKind.AUCTION_HOME, setup_hud=hud)

    def test_confirmed_absent_group_maps_with_empty_available(self) -> None:
        read: ScreenRead = self._setup_read(confirmed_absent=True)
        result: SetupObservation = setup_observation_from_read(
            read, available_instrument_ids=()
        )
        self.assertIsNone(result.instrument_group)
        self.assertEqual(result.available_instrument_ids, ())
        self.assertIs(result.venue, Venue.PEARL)
        self.assertIs(result.assistant, AssistantRole.XIAOZHI)
        self.assertEqual(result.assets, 221_846_547)

    def test_unconfirmed_absent_group_is_rejected(self) -> None:
        read: ScreenRead = self._setup_read(confirmed_absent=False)
        with self.assertRaisesRegex(PerceptionAssemblyError, "未装备占位"):
            setup_observation_from_read(read, available_instrument_ids=())

    def test_absent_group_cannot_claim_available_instruments(self) -> None:
        read: ScreenRead = self._setup_read(confirmed_absent=True)
        with self.assertRaisesRegex(PerceptionAssemblyError, "必须为空"):
            setup_observation_from_read(
                read, available_instrument_ids=(InstrumentId.LARGE_APPRAISAL,)
            )

    def test_overlay_home_is_not_a_ready_setup_state(self) -> None:
        read: ScreenRead = self._setup_read(
            confirmed_absent=True, overlay=HomeOverlay.INSTRUMENT_GROUP
        )
        with self.assertRaisesRegex(PerceptionAssemblyError, "存在弹层"):
            setup_observation_from_read(read, available_instrument_ids=())

    def _equipped_setup_read(self) -> ScreenRead:
        hud = SetupHudObservation(
            overlay=HomeOverlay.NONE,
            venue=Venue.PEARL,
            assistant=AssistantRole.XIAOZHI,
            instrument_group=InstrumentGroup.SUPREME,
            assets=221_846_547,
            issues=(),
        )
        return _read(PageKind.AUCTION_HOME, setup_hud=hud)

    def _panel(
        self, *, complete: bool, used_all: bool = True
    ) -> InstrumentPanelObservation:
        group: InstrumentGroup = InstrumentGroup.SUPREME
        rows = tuple(
            InstrumentPanelRow(
                instrument_id=instrument,
                text=instrument.value,
                used=used_all,
            )
            for instrument in group.instruments
        )
        available = (
            tuple(instrument for instrument in group.instruments if not used_all)
            if complete
            else ()
        )
        return InstrumentPanelObservation(
            group=group,
            rows=rows,
            available_instrument_ids=available,
            complete=complete,
            can_refill=True,
            issues=() if complete else ("instrument_panel: 不完整",),
        )

    def test_complete_all_used_panel_maps_with_empty_available(self) -> None:
        panel: InstrumentPanelObservation = self._panel(complete=True, used_all=True)
        result: SetupObservation = setup_observation_from_read(
            self._equipped_setup_read(),
            available_instrument_ids=(),
            instrument_panel=panel,
        )
        self.assertIs(result.instrument_group, InstrumentGroup.SUPREME)
        self.assertEqual(result.available_instrument_ids, ())

    def test_empty_available_without_complete_panel_is_still_rejected(self) -> None:
        with self.assertRaisesRegex(PerceptionAssemblyError, "不能为空"):
            setup_observation_from_read(
                self._equipped_setup_read(), available_instrument_ids=()
            )

    def test_incomplete_panel_cannot_confirm_all_used(self) -> None:
        panel: InstrumentPanelObservation = self._panel(complete=False)
        with self.assertRaisesRegex(PerceptionAssemblyError, "不完整"):
            setup_observation_from_read(
                self._equipped_setup_read(), instrument_panel=panel
            )

    def test_panel_group_must_match_hud_group(self) -> None:
        group: InstrumentGroup = InstrumentGroup.SUPER_APPRAISAL
        wrong = InstrumentPanelObservation(
            group=group,
            rows=(),
            available_instrument_ids=(),
            complete=True,
            can_refill=True,
        )
        with self.assertRaisesRegex(PerceptionAssemblyError, "不一致"):
            setup_observation_from_read(
                self._equipped_setup_read(), instrument_panel=wrong
            )

    def test_panel_available_must_match_explicit_available(self) -> None:
        panel: InstrumentPanelObservation = self._panel(
            complete=True, used_all=False
        )
        with self.assertRaisesRegex(PerceptionAssemblyError, "不一致"):
            setup_observation_from_read(
                self._equipped_setup_read(),
                available_instrument_ids=(InstrumentId.SUPREME_IDENTIFY,),
                instrument_panel=panel,
            )


class BidAmountAdaptationTests(unittest.TestCase):
    def _read(
        self,
        *,
        amount: int,
        read_ok: bool,
        empty: bool = False,
        round_no: int = 1,
    ) -> ScreenRead:
        return ScreenRead(
            page=PageMatch(
                PageKind.AUCTION_ROUND, round_no, 0.99, ("竞拍第1回合",)
            ),
            tokens=(),
            bid_amount_hud=BidAmountHudObservation(
                page=PageKind.AUCTION_ROUND,
                round_no=round_no,
                amount=amount,
                read_ok=read_ok,
                empty=empty,
            ),
        )

    def _quality(
        self, *, stable: bool = True, foreground: bool = True, window_ok: bool = True
    ) -> FrameQuality:
        return FrameQuality(
            window_ok=window_ok,
            foreground=foreground,
            stable=stable,
            notes=(),
            source=FrameSource.SCREEN,
        )

    def test_entered_amount_maps_to_domain_observation(self) -> None:
        result: BidAmountObservation | None = bid_amount_observation_from_read(
            self._read(amount=123456, read_ok=True), self._quality()
        )
        self.assertIsNotNone(result)
        if result is not None:
            self.assertEqual(result.amount, 123456)
            self.assertEqual(result.round_no, 1)
            self.assertIs(result.page, PageKind.AUCTION_ROUND)
            self.assertTrue(result.is_trustworthy)

    def test_empty_and_unread_amounts_have_distinct_mapping(self) -> None:
        empty: BidAmountObservation | None = bid_amount_observation_from_read(
            self._read(amount=0, read_ok=True, empty=True), self._quality()
        )
        self.assertIsNotNone(empty)
        if empty is not None:
            self.assertEqual(empty.amount, 0)
            self.assertTrue(empty.is_trustworthy)
        unread: BidAmountObservation | None = bid_amount_observation_from_read(
            self._read(amount=0, read_ok=False), self._quality()
        )
        self.assertIsNone(unread)

    def test_frame_quality_is_carried_into_trustworthy_flag(self) -> None:
        result: BidAmountObservation | None = bid_amount_observation_from_read(
            self._read(amount=123456, read_ok=True),
            self._quality(foreground=False),
        )
        self.assertIsNotNone(result)
        if result is not None:
            self.assertFalse(result.is_trustworthy)

    def test_round_mismatch_returns_none(self) -> None:
        read: ScreenRead = self._read(amount=123456, read_ok=True, round_no=1)
        bad: ScreenRead = ScreenRead(
            page=PageMatch(PageKind.AUCTION_ROUND, 2, 0.99, ("竞拍第2回合",)),
            tokens=read.tokens,
            bid_amount_hud=read.bid_amount_hud,
        )
        self.assertIsNone(
            bid_amount_observation_from_read(bad, self._quality())
        )

    def test_missing_bid_entry_returns_none(self) -> None:
        read: ScreenRead = ScreenRead(
            page=PageMatch(
                PageKind.AUCTION_ROUND, 1, 0.99, ("竞拍第1回合",)
            ),
            tokens=(),
            bid_amount_hud=None,
        )
        self.assertIsNone(
            bid_amount_observation_from_read(read, self._quality())
        )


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
