"""P7 实机快速探针：只做少量固定区域的 rec-only OCR（不做全图检测）。

为什么需要：全图 RapidOCR 在本机约 3.2~4.1 秒，其中 **det 检测模型约 2.4 秒**，
rec 约 1.2 秒。每回合重复全图 OCR 不可能在 40 秒倒计时内完成。P7 把“页面/回合
确认、出价回读”改为只识别固定小区域（单区约 20~100ms），只在读完整回合 HUD /
结算 HUD 时做一次全图 OCR；网格三页只稳定抓屏后走模板识别（3 页约 1.1 秒）。

安全边界：
- 只返回能被严格文案正则确认的页面（回合页 / 结算页 / 拍卖主页）；其余返回
  ``None``，由调用方回退到完整 ``observe_live``，不拿弱证据当页面。
- ``quick_bid_amount`` 只在“确认出价”按钮文案命中、且出价金额区域被严格解析为
  精确整数/合法空输入时返回；任何不确定都返回 ``None``，调用方回退完整 OCR。
- 所有区域坐标只覆盖 1920×1080 当前标定；UI 改版时必须重新标定。
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from PIL import Image

from nte_auction.domain.enums import InstrumentGroup, InstrumentId, PageKind
from nte_auction.domain.observations import BidAmountObservation, PageObservation
from nte_auction.perception.frame import Frame
from nte_auction.perception.hud import (
    BID_AMOUNT_REC_REGION,
    BidAmountHudObservation,
    _bid_amount_from_rec,
)
from nte_auction.perception.observations import instrument_id_from_ui_text
from nte_auction.perception.ocr import OcrReader, OcrRegion
from nte_auction.perception.page import find_round_number
from nte_auction.perception.textutil import compact_text

# 当前版本 1920×1080 客户区的固定小区域（真实截图实测；仅覆盖本标定版本）。
ROUND_HEADER_QUICK_REGION: OcrRegion = OcrRegion(760, 140, 1110, 225)
SETTLEMENT_TITLE_QUICK_REGION: OcrRegion = OcrRegion(40, 115, 430, 235)
HOME_START_QUICK_REGION: OcrRegion = OcrRegion(1420, 940, 1830, 1040)
BID_CONFIRM_MARKER_QUICK_REGION: OcrRegion = OcrRegion(1180, 915, 1420, 1000)

# P7 实时准备页快速区域（2026-12-20 实机截图/离线夹具标定；1920×1080）。
# 主页当前仪器组名在卡片标题行；“请选择仪器组合”占位在卡片描述行。
HOME_GROUP_QUICK_REGION: OcrRegion = OcrRegion(1180, 745, 1600, 815)
HOME_GROUP_PLACEHOLDER_QUICK_REGION: OcrRegion = OcrRegion(1230, 870, 1650, 935)
HOME_VENUE_QUICK_REGION: OcrRegion = OcrRegion(1180, 585, 1540, 660)
HOME_ASSETS_QUICK_REGION: OcrRegion = OcrRegion(1000, 20, 1900, 110)
# 仪器组弹层标题与底部按钮（“一键补全” / “购买并使用” / “使用”）。
PANEL_TITLE_QUICK_REGION: OcrRegion = OcrRegion(80, 125, 240, 185)
PANEL_ACTION_QUICK_REGION: OcrRegion = OcrRegion(250, 910, 1000, 1020)
# 右侧清单前 5 行的「标题行」（只截标题，不含下方说明，rec-only 可精确读到仪器名）。
PANEL_PREVIEW_ROW_QUICK_REGIONS: tuple[OcrRegion, ...] = (
    OcrRegion(580, 292, 1000, 332),
    OcrRegion(580, 424, 1000, 464),
    OcrRegion(580, 556, 1000, 596),
    OcrRegion(580, 688, 1000, 728),
    OcrRegion(580, 820, 1000, 860),
)
# 目标组名滚动到位后的核对区域。高级泛用滚到底再上滚 5 格时标题被列表上沿裁掉，
# rec-only 会误读首字；该组不靠此处通过，改由点击后的右侧行精确指纹核对。
GROUP_TARGET_LABEL_QUICK_REGIONS: Mapping[InstrumentGroup, OcrRegion] = MappingProxyType(
    {
        InstrumentGroup.GENERAL_BASIC: OcrRegion(70, 230, 320, 300),
        InstrumentGroup.GENERAL_ADVANCED: OcrRegion(70, 210, 320, 295),
        InstrumentGroup.APPRAISAL_ADVANCED: OcrRegion(70, 215, 320, 295),
        InstrumentGroup.SUPER_APPRAISAL: OcrRegion(70, 355, 320, 455),
        InstrumentGroup.SUPER_VALUATION: OcrRegion(70, 530, 320, 630),
        InstrumentGroup.SUPREME: OcrRegion(70, 710, 320, 805),
    }
)


def quick_page_observation(frame: Frame, ocr: OcrReader) -> PageObservation | None:
    """少量区域 OCR → 可信 PageObservation；无法确认返回 None（调用方回退全图）。"""
    quality = frame.quality
    if not quality.is_trustworthy:
        return None
    image: Image.Image = frame.image
    round_text: str = ocr.read_region(image, ROUND_HEADER_QUICK_REGION)
    round_match = find_round_number(round_text)
    if round_match is not None:
        return PageObservation(
            page=PageKind.AUCTION_ROUND,
            round_no=round_match.round_no,
            stable=quality.stable,
            foreground=quality.foreground,
            window_ok=quality.window_ok,
        )
    settlement_text: str = compact_text(
        ocr.read_region(image, SETTLEMENT_TITLE_QUICK_REGION)
    )
    if "竞拍结束" in settlement_text:
        return PageObservation(
            page=PageKind.AUCTION_SETTLEMENT,
            round_no=0,
            stable=quality.stable,
            foreground=quality.foreground,
            window_ok=quality.window_ok,
        )
    home_text: str = compact_text(ocr.read_region(image, HOME_START_QUICK_REGION))
    if "开始匹配" in home_text:
        return PageObservation(
            page=PageKind.AUCTION_HOME,
            round_no=0,
            stable=quality.stable,
            foreground=quality.foreground,
            window_ok=quality.window_ok,
        )
    return None


def quick_bid_amount(
    frame: Frame, ocr: OcrReader
) -> BidAmountObservation | None:
    """快速回读出价输入层金额：区域确认“确认出价”按钮 + 严格金额解析。

    成功返回带帧质量位的 ``BidAmountObservation``；任何页面不确定/区域读不到/
    金额格式不严格都返回 None（由调用方回退完整 OCR，再按原安全门处理）。
    """
    quality = frame.quality
    if not quality.is_trustworthy:
        return None
    image: Image.Image = frame.image
    round_match = find_round_number(
        ocr.read_region(image, ROUND_HEADER_QUICK_REGION)
    )
    if round_match is None:
        return None
    marker: str = compact_text(
        ocr.read_region(image, BID_CONFIRM_MARKER_QUICK_REGION)
    )
    if "确认出价" not in marker:
        return None
    evidence = _bid_amount_from_rec(ocr.read_region(image, BID_AMOUNT_REC_REGION))
    if not evidence.read_ok:
        return None
    return BidAmountObservation(
        page=PageKind.AUCTION_ROUND,
        round_no=round_match.round_no,
        amount=evidence.amount,
        stable=quality.stable,
        foreground=quality.foreground,
        window_ok=quality.window_ok,
    )


def quick_bid_hud(
    frame: Frame, ocr: OcrReader
) -> BidAmountHudObservation | None:
    """诊断用：与 ``quick_bid_amount`` 相同区域，返回 HUD 结构（只读）。"""
    amount: BidAmountObservation | None = quick_bid_amount(frame, ocr)
    if amount is None:
        return None
    return BidAmountHudObservation(
        page=amount.page,
        round_no=amount.round_no,
        amount=amount.amount,
        read_ok=True,
        empty=amount.amount == 0,
    )


def quick_home_texts(image: Image.Image, ocr: OcrReader) -> tuple[str, str, bool]:
    """快速读主页三件事：当前组名原文、开始匹配、是否未装备占位。

    返回 ``(group_text, start_text, placeholder_visible)``；均经 compact_text。
    只做小区域 rec-only，不做全图检测；调用方仍需确认这是正常主页（面板标题
    不存在等），不把单个弱文本当完整准备页观测。
    """
    group_text: str = compact_text(ocr.read_region(image, HOME_GROUP_QUICK_REGION))
    start_text: str = compact_text(ocr.read_region(image, HOME_START_QUICK_REGION))
    placeholder_text: str = compact_text(
        ocr.read_region(image, HOME_GROUP_PLACEHOLDER_QUICK_REGION)
    )
    return group_text, start_text, "请选择仪器" in placeholder_text


def quick_panel_texts(image: Image.Image, ocr: OcrReader) -> tuple[str, str]:
    """快速读仪器组弹层：``(标题文案, 底部按钮文案)``；均经 compact_text。"""
    title: str = compact_text(ocr.read_region(image, PANEL_TITLE_QUICK_REGION))
    action: str = compact_text(ocr.read_region(image, PANEL_ACTION_QUICK_REGION))
    return title, action


def quick_panel_preview_rows(
    image: Image.Image, ocr: OcrReader
) -> tuple[InstrumentId | None, ...]:
    """快速读弹层右侧预览清单的可见仪器标题（最多前 5 行，遇空行停止）。

    返回按行顺序的 ``InstrumentId``（无法映射的行保留 None，由调用方拒绝）。
    用于点击目标组卡后核对“预览的确实是目标组”：前 5 行足以唯一区分 6 组。
    对只显示 3 行的初级泛用，后两行为空；不把空行当漏读。
    """
    rows: list[InstrumentId | None] = []
    for region in PANEL_PREVIEW_ROW_QUICK_REGIONS:
        text: str = compact_text(ocr.read_region(image, region))
        if not text:
            break
        rows.append(instrument_id_from_ui_text(text))
    return tuple(rows)


def preview_rows_match_group(
    rows: tuple[InstrumentId | None, ...], group: InstrumentGroup
) -> bool:
    """快速预览行是否与目标组开头完全一致（前 5 行；初级泛用 3 行全部）。"""
    if not isinstance(group, InstrumentGroup):
        return False
    expected: tuple[InstrumentId, ...] = group.instruments[:5]
    return bool(rows) and len(rows) == len(expected) and rows == expected


__all__: list[str] = [
    "BID_CONFIRM_MARKER_QUICK_REGION",
    "GROUP_TARGET_LABEL_QUICK_REGIONS",
    "HOME_ASSETS_QUICK_REGION",
    "HOME_GROUP_PLACEHOLDER_QUICK_REGION",
    "HOME_GROUP_QUICK_REGION",
    "HOME_START_QUICK_REGION",
    "HOME_VENUE_QUICK_REGION",
    "PANEL_ACTION_QUICK_REGION",
    "PANEL_PREVIEW_ROW_QUICK_REGIONS",
    "PANEL_TITLE_QUICK_REGION",
    "ROUND_HEADER_QUICK_REGION",
    "SETTLEMENT_TITLE_QUICK_REGION",
    "quick_bid_amount",
    "quick_bid_hud",
    "quick_home_texts",
    "quick_page_observation",
    "quick_panel_preview_rows",
    "quick_panel_texts",
    "preview_rows_match_group",
]
