"""画面 HUD 的读取器：回合页 / 结算页 / 拍卖主页 / 举报页，以及只读解释器。

所有读取函数都接收 1920×1080 RGB 的 PIL 图 + 该图的全图 OCR token；
固定区域用 ``OcrReader.read_region`` 做 rec-only 补读。本模块不做截屏、
不点击、不滚动、不做业务决定。
"""

from __future__ import annotations

import hashlib
import re
import threading
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from PIL import Image

from nte_auction.domain.enums import (
    BoxType,
    InstrumentGroup,
    PageKind,
    Venue,
)
from nte_auction.models.bidding import AssistantRole, Player
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.valuation.contracts import InfoObservation
from nte_auction.perception.ocr import (
    DESIGN_HEIGHT,
    DESIGN_WIDTH,
    OcrReader,
    OcrRegion,
    OcrToken,
    RapidOcrReader,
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
)
from nte_auction.perception.parsing import (
    AmountParseError,
    DisplayModeResolution,
    HistoryValue,
    count_slot_header_digits,
    extract_amount_after_label,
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
from nte_auction.perception.textutil import (
    compact_text,
    ordered_tokens,
    region_text,
    token_in_region,
    tokens_compact,
    tokens_in_region,
    tokens_raw_compact,
)

__all__: list[str] = [
    "ROUND_NAME_BANDS",
    "ROUND_ORANGE_BANDS",
    "ROUND_SLOT_HEADER_BANDS",
    "ROUND_REVEAL_BANDS",
    "SelfDetection",
    "measure_nameplate_orange_ratios",
    "detect_self_player",
    "RoundHudObservation",
    "RoundDisplayMode",
    "RevealedBidKind",
    "RevealedBid",
    "SettlementHudObservation",
    "SetupHudObservation",
    "ReportRowObservation",
    "ReportHudObservation",
    "ScreenRead",
    "read_round_hud",
    "read_settlement_hud",
    "read_setup_hud",
    "read_report_hud",
    "ReadOnlyInterpreter",
    "parse_info_observations",
    "parse_info_statement",
    "parse_info_window",
    "merge_info_observations",
]

# ---------------------------------------------------------------------------
# 1080p 固定区域（来自对 35 张截图的核对；见 docs/游戏规则.md §9）
# ---------------------------------------------------------------------------

ESTIMATE_REGION: OcrRegion = OcrRegion(1440, 125, 1850, 220)
ASSETS_REGION: OcrRegion = OcrRegion(1400, 25, 1880, 105)
COUNTDOWN_REGION: OcrRegion = OcrRegion(880, 50, 1045, 110)
BUFF_REGION: OcrRegion = OcrRegion(840, 920, 1120, 980)
BOX_REGION: OcrRegion = OcrRegion(740, 980, 1190, 1045)

# 四位玩家名牌（1~4 楼）；行1 的 y 带略高，其余按房间列表。
ROUND_NAME_BANDS: tuple[OcrRegion, ...] = (
    OcrRegion(130, 181, 470, 220),
    OcrRegion(130, 337, 470, 384),
    OcrRegion(130, 500, 470, 545),
    OcrRegion(130, 659, 470, 705),
)

# 橙色名牌统计带（x=130..430，各玩家名牌所在 y 带；含自己时占比约 19~26%）。
ROUND_ORANGE_BANDS: tuple[OcrRegion, ...] = (
    OcrRegion(130, 180, 430, 240),
    OcrRegion(130, 340, 430, 410),
    OcrRegion(130, 500, 430, 575),
    OcrRegion(130, 660, 430, 735),
)

# 正常布局的回合数字槽号带（1..5 列）。
ROUND_SLOT_HEADER_BANDS: tuple[OcrRegion, ...] = (
    OcrRegion(140, 218, 545, 243),
    OcrRegion(140, 378, 545, 401),
    OcrRegion(140, 538, 545, 563),
    OcrRegion(140, 699, 545, 722),
)

# 公示动画的四个居中大号值区（第[1-4]名 / 金额 / 0）。
ROUND_REVEAL_BANDS: tuple[OcrRegion, ...] = (
    OcrRegion(225, 238, 415, 300),
    OcrRegion(225, 398, 415, 460),
    OcrRegion(225, 558, 415, 620),
    OcrRegion(225, 720, 415, 772),
)

# 正常布局的已完成回合历史槽：4 行 × 5 列（第 6 回合沿用第 5 列规则，未观察到）。
HISTORY_ROW_BANDS: tuple[tuple[int, int], ...] = (
    (280, 330),
    (440, 490),
    (600, 650),
    (760, 810),
)
HISTORY_COL_BANDS: tuple[tuple[int, int], ...] = (
    (140, 225),
    (225, 305),
    (305, 385),
    (385, 465),
    (465, 545),
)

# 结算页区域。
SETTLEMENT_WINNER_REGION: OcrRegion = OcrRegion(150, 255, 420, 340)
SETTLEMENT_DEAL_REGION: OcrRegion = OcrRegion(90, 495, 330, 590)
SETTLEMENT_ACTUAL_REGION: OcrRegion = OcrRegion(450, 495, 740, 590)
SETTLEMENT_PROFIT_REGION: OcrRegion = OcrRegion(740, 495, 1090, 590)
SETTLEMENT_BONUS_REGION: OcrRegion = OcrRegion(790, 960, 1160, 1045)
SETTLEMENT_ASSISTANT_REGION: OcrRegion = OcrRegion(850, 340, 1200, 430)

# 拍卖主页（含遮罩）区域。
SETUP_ASSETS_REGIONS: tuple[OcrRegion, ...] = (
    OcrRegion(1000, 20, 1900, 110),
    OcrRegion(30, 20, 600, 105),
)
SETUP_ASSISTANT_REGION: OcrRegion = OcrRegion(1600, 840, 1880, 950)
SETUP_GROUP_TOP_REGION: OcrRegion = OcrRegion(60, 220, 310, 300)

# 橙色名牌像素阈值（实测自己行占比 0.19~0.26，其他行 0.00）。
ORANGE_MIN_RED: int = 140
ORANGE_MIN_GREEN: int = 50
ORANGE_MAX_GREEN: int = 190
ORANGE_MAX_BLUE: int = 100
ORANGE_RED_MINUS_GREEN: int = 40
SELF_ORANGE_RATIO_THRESHOLD: float = 0.05
_SELF_RATIO_EPS: float = 1e-9

_FULL_SLOT_DIGIT_RE: re.Pattern[str] = re.compile(r"^[1-5]$")
_UID_DIGITS_RE: re.Pattern[str] = re.compile(r"UID[:：]?(\d{6,})")
_PLAIN_DIGITS_RE: re.Pattern[str] = re.compile(r"(\d{9,})")


@dataclass(frozen=True, slots=True)
class ReportRowObservation:
    """举报界面的一行（对手列表，从上到下）。

    ``level`` 的 0 在 P2 语义里是“已退出”，所以另带 ``level_read_ok``：
    等级没读到时 ``level=0`` 但 ``level_read_ok=False``（adapter 应拒绝映射）。
    """

    uid: str
    name: str
    level: int
    level_read_ok: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.uid, str):
            raise ValueError(f"ReportRowObservation.uid 必须是 str：{self.uid!r}")
        if not isinstance(self.name, str):
            raise ValueError(f"ReportRowObservation.name 必须是 str：{self.name!r}")
        if not isinstance(self.level, int) or isinstance(self.level, bool) or not 0 <= self.level <= 999:
            raise ValueError(f"ReportRowObservation.level 必须是 0..999：{self.level!r}")
        if not isinstance(self.level_read_ok, bool):
            raise ValueError("ReportRowObservation.level_read_ok 必须是 bool")


@dataclass(frozen=True, slots=True)
class ReportHudObservation:
    """举报界面观测：只有对手行（当前版本截图 3 行，不含自己）。"""

    rows: tuple[ReportRowObservation, ...]
    issues: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.rows, tuple):
            raise ValueError("ReportHudObservation.rows 必须是 tuple")
        for row in self.rows:
            if not isinstance(row, ReportRowObservation):
                raise ValueError(f"rows 元素必须是 ReportRowObservation：{row!r}")
        if not isinstance(self.issues, tuple):
            raise ValueError("ReportHudObservation.issues 必须是 tuple")


def _ensure_int(name: str, value: int, minimum: int = 0) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise ValueError(f"{name} 必须是 >= {minimum} 的 int：{value!r}")


@dataclass(frozen=True, slots=True)
class SettlementHudObservation:
    """结算页的结构化观测；``result`` 需要 self_name，由 adapter 判定，不在此处。"""

    winner_name: str
    deal_price: int
    actual_value: int
    profit_loss: int
    bonus: int
    system_estimate: int
    assets: int
    assistant: AssistantRole
    issues: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.winner_name, str):
            raise ValueError(f"SettlementHudObservation.winner_name 必须是 str：{self.winner_name!r}")
        _ensure_int("SettlementHudObservation.deal_price", self.deal_price)
        _ensure_int("SettlementHudObservation.actual_value", self.actual_value)
        if not isinstance(self.profit_loss, int) or isinstance(self.profit_loss, bool):
            raise ValueError(f"SettlementHudObservation.profit_loss 必须是 int：{self.profit_loss!r}")
        _ensure_int("SettlementHudObservation.bonus", self.bonus)
        _ensure_int("SettlementHudObservation.system_estimate", self.system_estimate)
        _ensure_int("SettlementHudObservation.assets", self.assets)
        if not isinstance(self.assistant, AssistantRole):
            raise ValueError(f"非法 assistant：{self.assistant!r}")
        if not isinstance(self.issues, tuple):
            raise ValueError("SettlementHudObservation.issues 必须是 tuple")


@dataclass(frozen=True, slots=True)
class SetupHudObservation:
    """拍卖主页（含会场选择/仪器组/确认弹层）的结构化观测。"""

    overlay: HomeOverlay
    venue: Venue | None
    assistant: AssistantRole
    instrument_group: InstrumentGroup | None
    assets: int
    issues: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.overlay, HomeOverlay):
            raise ValueError(f"非法 overlay：{self.overlay!r}")
        if self.venue is not None and not isinstance(self.venue, Venue):
            raise ValueError(f"非法 venue：{self.venue!r}")
        if not isinstance(self.assistant, AssistantRole):
            raise ValueError(f"非法 assistant：{self.assistant!r}")
        if self.instrument_group is not None and not isinstance(self.instrument_group, InstrumentGroup):
            raise ValueError(f"非法 instrument_group：{self.instrument_group!r}")
        _ensure_int("SetupHudObservation.assets", self.assets)
        if not isinstance(self.issues, tuple):
            raise ValueError("SetupHudObservation.issues 必须是 tuple")


@dataclass(frozen=True, slots=True)
class ScreenRead:
    """一次只读解释的完整结果；对应页面之外 HUD 字段为 None。"""

    page: PageMatch
    tokens: tuple[OcrToken, ...]
    round_hud: RoundHudObservation | None = None
    setup_hud: SetupHudObservation | None = None
    settlement_hud: SettlementHudObservation | None = None
    report_hud: ReportHudObservation | None = None
    issues: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.page, PageMatch):
            raise ValueError("ScreenRead.page 必须是 PageMatch")
        if not isinstance(self.tokens, tuple):
            raise ValueError("ScreenRead.tokens 必须是 tuple")
        if not isinstance(self.issues, tuple):
            raise ValueError("ScreenRead.issues 必须是 tuple")


@dataclass(frozen=True, slots=True)
class SelfDetection:
    """橙色名牌判定结果；``found=False`` 时 ``index`` 无意义（为 0）。"""

    found: bool
    index: int
    ratios: tuple[float, float, float, float]

    def __post_init__(self) -> None:
        if not isinstance(self.found, bool):
            raise ValueError("SelfDetection.found 必须是 bool")
        if not isinstance(self.index, int) or isinstance(self.index, bool) or not 0 <= self.index <= 3:
            raise ValueError(f"SelfDetection.index 必须是 0..3：{self.index!r}")
        if not isinstance(self.ratios, tuple) or len(self.ratios) != 4:
            raise ValueError("SelfDetection.ratios 必须是长度 4 的 tuple")


def measure_nameplate_orange_ratios(image: Image.Image) -> tuple[float, float, float, float]:
    """统计四个玩家名牌带内“橙色像素”占比（纯图像，不依赖 OCR）。

    橙色判据：R>140、50<G<190、B<100、R>G+40（三通道按 0..255 计）。
    """
    if not isinstance(image, Image.Image):
        raise TypeError(f"需要 PIL.Image.Image：{type(image).__name__}")
    if image.size != (DESIGN_WIDTH, DESIGN_HEIGHT):
        raise ValueError(
            f"橙色名牌判定要求 1920×1080 图，实际 {image.size[0]}×{image.size[1]}"
        )
    rgb: Image.Image = image.convert("RGB")
    array: np.ndarray = np.asarray(rgb, dtype=np.int16)
    ratios: list[float] = []
    for region in ROUND_ORANGE_BANDS:
        patch: np.ndarray = array[region.y0:region.y1, region.x0:region.x1]
        red: np.ndarray = patch[:, :, 0]
        green: np.ndarray = patch[:, :, 1]
        blue: np.ndarray = patch[:, :, 2]
        mask: np.ndarray = (
            (red > ORANGE_MIN_RED)
            & (green > ORANGE_MIN_GREEN)
            & (green < ORANGE_MAX_GREEN)
            & (blue < ORANGE_MAX_BLUE)
            & (red > green + ORANGE_RED_MINUS_GREEN)
        )
        ratios.append(float(mask.mean()))
    return (ratios[0], ratios[1], ratios[2], ratios[3])


def detect_self_player(
    image: Image.Image,
    *,
    threshold: float = SELF_ORANGE_RATIO_THRESHOLD,
) -> SelfDetection:
    """用橙色名牌像素找自己所在行（0..3）；找不到时 found=False。"""
    ratios: tuple[float, float, float, float] = measure_nameplate_orange_ratios(image)
    best_index: int = 0
    best_ratio: float = ratios[0]
    for index in range(1, 4):
        if ratios[index] > best_ratio:
            best_index: int = index
            best_ratio: float = ratios[index]
    found: bool = best_ratio + _SELF_RATIO_EPS >= threshold
    if not found:
        best_index: int = 0
    return SelfDetection(found=found, index=best_index, ratios=ratios)


@dataclass(frozen=True, slots=True)
class _IntRead:
    """内部数值读取结果：ok=False 表示没读到（value 恒为 0）。"""

    ok: bool
    value: int = 0


@dataclass(frozen=True, slots=True)
class _ReadContext:
    """一次 HUD 读取共享的图/token/OCR 读取器。"""

    image: Image.Image
    tokens: tuple[OcrToken, ...]
    ocr: OcrReader

    def rec(self, region: OcrRegion) -> str:
        return self.ocr.read_region(self.image, region)

    def full_text(self, region: OcrRegion) -> str:
        return region_text(self.tokens, region)

    def full_texts(self, region: OcrRegion) -> tuple[str, ...]:
        return tuple(token.text for token in tokens_in_region(self.tokens, region))


def _read_estimate(ctx: _ReadContext) -> _IntRead:
    """rec-only 优先；失败再用全图 token（兼容“当前估价：1”+“108,307”拆行）。"""
    rec_text: str = ctx.rec(ESTIMATE_REGION)
    if rec_text:
        try:
            return _IntRead(ok=True, value=parse_estimate_texts([rec_text]))
        except AmountParseError:
            pass
    full_texts: list[str] = list(ctx.full_texts(ESTIMATE_REGION))
    if full_texts:
        try:
            return _IntRead(ok=True, value=parse_estimate_texts(full_texts))
        except AmountParseError:
            pass
    return _IntRead(ok=False)


def _read_assets(ctx: _ReadContext) -> _IntRead:
    """回合/结算页的「我的资产」；rec-only 优先，全图 token 兜底。"""
    rec_text: str = ctx.rec(ASSETS_REGION)
    if "资产" in compact_text(rec_text):
        try:
            return _IntRead(ok=True, value=parse_assets_text(rec_text))
        except AmountParseError:
            pass
    region_texts: list[str] = list(ctx.full_texts(ASSETS_REGION))
    page_texts: list[str] = [token.text for token in ordered_tokens(ctx.tokens)]
    for token_texts in (region_texts, page_texts):
        try:
            value: int = extract_amount_after_label(token_texts, "我的资产")
            return _IntRead(ok=True, value=value)
        except AmountParseError:
            continue
    return _IntRead(ok=False)


def _read_countdown(ctx: _ReadContext) -> _IntRead:
    rec_text: str = ctx.rec(COUNTDOWN_REGION)
    if rec_text:
        try:
            return _IntRead(ok=True, value=parse_countdown_seconds(rec_text))
        except ValueError:
            pass
    full_text: str = ctx.full_text(COUNTDOWN_REGION)
    if full_text:
        try:
            return _IntRead(ok=True, value=parse_countdown_seconds(full_text))
        except ValueError:
            pass
    return _IntRead(ok=False)


def _find_assistant(text: str) -> AssistantRole:
    compact: str = compact_text(text)
    for role in AssistantRole:
        if role is AssistantRole.UNKNOWN:
            continue
        if role.value in compact:
            return role
    return AssistantRole.UNKNOWN


def _find_instrument_group_in_tokens(tokens: Sequence[OcrToken]) -> InstrumentGroup | None:
    for token in ordered_tokens(tokens):
        text: str = compact_text(token.text)
        for group in InstrumentGroup:
            if text == compact_text(group.value):
                return group
    return None


def _parse_instrument_group_text(text: str) -> InstrumentGroup | None:
    compact: str = compact_text(text)
    for group in InstrumentGroup:
        if compact_text(group.value) in compact:
            return group
    return None


def _count_full_slot_digits(tokens: Sequence[OcrToken]) -> int:
    """全图 OCR token 中落在槽位表头带里的独立 1..5 个数（rec-only 的兜底信号）。"""
    count: int = 0
    for token in tokens:
        text: str = compact_text(token.text)
        if _FULL_SLOT_DIGIT_RE.fullmatch(text) is None:
            continue
        for band in ROUND_SLOT_HEADER_BANDS:
            if token_in_region(token, band):
                count += 1
                break
    return count


def _history_region(row_index: int, col_index: int) -> OcrRegion:
    row_band: tuple[int, int] = HISTORY_ROW_BANDS[row_index]
    col_band: tuple[int, int] = HISTORY_COL_BANDS[col_index]
    return OcrRegion(col_band[0], row_band[0], col_band[1], row_band[1])


def read_round_hud(
    image: Image.Image,
    tokens: Sequence[OcrToken],
    ocr: OcrReader,
    *,
    page: PageMatch | None = None,
) -> RoundHudObservation:
    """读取一个回合页（含出价输入层或公示动画）的全部结构化字段。"""
    token_tuple: tuple[OcrToken, ...] = tuple(tokens)
    ctx: _ReadContext = _ReadContext(image=image, tokens=token_tuple, ocr=ocr)
    issues: list[str] = []

    round_no: int = 0
    if page is not None and page.page is PageKind.AUCTION_ROUND:
        round_no: int = page.round_no
    else:
        found: RoundNumberMatch | None = find_round_number(tokens_compact(token_tuple))
        if found is not None:
            round_no: int = found.round_no
    if round_no == 0:
        raise ValueError("read_round_hud 需要能识别出回合号的回合页")

    overlay: RoundOverlay = classify_round_overlay(token_tuple)

    estimate: _IntRead = _read_estimate(ctx)
    if not estimate.ok:
        issues.append("system_estimate: 未读到")
    assets: _IntRead = _read_assets(ctx)
    if not assets.ok:
        issues.append("assets: 未读到")
    countdown: _IntRead = _read_countdown(ctx)
    if not countdown.ok:
        issues.append("countdown_seconds: 未读到")

    # buff：优先底部中间区域 rec-only（会带图标前缀），再用同区全图 token。
    buff_text: str = ctx.rec(BUFF_REGION)
    buff: FieldBuff | None = parse_field_buff(buff_text)
    if buff is None:
        buff_text: str = ctx.full_text(BUFF_REGION)
        buff: FieldBuff | None = parse_field_buff(buff_text)
    if buff is None:
        if "加倍" in compact_text(buff_text):
            issues.append("buff: 识别到「加倍」但感叹号个数无法判定（不猜紫/金）")
        else:
            issues.append("buff: 未读到")

    # box：底部区域 rec-only；全图 token 兜底（常拆成箱名+括号提示两段）。
    box_text: str = ctx.rec(BOX_REGION)
    box: BoxType | None = parse_box_type(box_text)
    if box is None:
        box_text: str = ctx.full_text(BOX_REGION)
        box: BoxType | None = parse_box_type(box_text)
    if box is None:
        issues.append("box: 未读到")
    venue: Venue | None = venue_for_box(box) if box is not None else None
    if venue is None:
        issues.append("venue: 未读到（box 未识别，无法推导会场）")

    info_result: InfoParseResult = parse_info_window(token_tuple)
    infos: tuple[InfoObservation, ...] = info_result.observations
    issues.extend(info_result.issues)

    # 玩家名：全图 token 原文优先（多 token 的「长数字昵称 + #39」按 x 合并；
    # 不做 NFKC，保留游戏原本的全角括号/感叹号）；全图没读到时再 rec-only 补读。
    names: list[str] = []
    for row_index, band in enumerate(ROUND_NAME_BANDS):
        name: str = tokens_raw_compact(tokens_in_region(ctx.tokens, band))
        if not name:
            name: str = compact_text(ctx.rec(band))
        if not name:
            issues.append(f"players[{row_index + 1}].name: 未读到")
        names.append(name)

    detection: SelfDetection = detect_self_player(image)
    if not detection.found:
        issues.append("is_myself: 未检测到橙色名牌，无法确定自己所在行")
    else:
        above: int = 0
        for ratio in detection.ratios:
            if ratio + _SELF_RATIO_EPS >= SELF_ORANGE_RATIO_THRESHOLD:
                above += 1
        if above > 1:
            issues.append(f"is_myself: {above} 行橙色占比超阈值，取占比最高行")
    self_index: int = detection.index if detection.found else -1

    # 显示模式：槽位表头带 rec-only（NFKC 后数 1..5），全图独立数字兜底。
    slot_texts: list[str] = []
    for region in ROUND_SLOT_HEADER_BANDS:
        slot_texts.append(ctx.rec(region))
    reveal_texts: list[str] = []
    for region in ROUND_REVEAL_BANDS:
        reveal_texts.append(ctx.rec(region))
    full_slot_digit_count: int = _count_full_slot_digits(token_tuple)
    resolution: DisplayModeResolution = resolve_display_mode(
        slot_texts, reveal_texts, full_slot_digit_count
    )
    display_mode: RoundDisplayMode = resolution.mode
    revealed_bids: tuple[RevealedBid | None, ...] = resolution.revealed_bids
    history_complete: bool = display_mode is RoundDisplayMode.NORMAL

    histories: list[list[int]] = []
    for _ in range(4):
        histories.append([0, 0, 0, 0, 0, 0])

    if display_mode is RoundDisplayMode.NORMAL:
        for row_index in range(4):
            for col_index in range(round_no - 1):
                region: OcrRegion = _history_region(row_index, col_index)
                full_value: HistoryValue = parse_history_value(ctx.full_text(region))
                rec_value: HistoryValue = parse_history_value(ctx.rec(region))
                chosen: HistoryValue = full_value
                if not full_value.ok and rec_value.ok:
                    chosen: HistoryValue = rec_value
                elif full_value.ok and rec_value.ok:
                    same: bool = (
                        full_value.value == rec_value.value
                        and full_value.is_rank == rec_value.is_rank
                    )
                    if not same:
                        history_complete: bool = False
                        issues.append(
                            f"history[{row_index + 1}][{col_index + 1}]: "
                            f"全图({full_value.value})与局部({rec_value.value})不一致，采用全图"
                        )
                if chosen.ok:
                    histories[row_index][col_index] = chosen.value
                else:
                    history_complete: bool = False
                    issues.append(f"history[{row_index + 1}][{col_index + 1}]: 未读到合法值")
    elif display_mode is RoundDisplayMode.BID_REVEAL_PARTIAL:
        valid_count: int = 0
        for bid in revealed_bids:
            if bid is not None:
                valid_count += 1
        issues.append(
            f"revealed_bids: 仅 {valid_count}/4 个有效（公示动画未完整，不能当完整观测）"
        )

    players: list[Player] = []
    for index in range(4):
        history: tuple[int, ...] = tuple(histories[index])
        exited: bool = False
        if history_complete:
            for round_index in range(round_no - 1):
                if history[round_index] == 0:
                    exited: bool = True
                    break
        if not exited:
            revealed: RevealedBid | None = revealed_bids[index]
            if (
                revealed is not None
                and revealed.kind is RevealedBidKind.AMOUNT
                and revealed.amount == 0
            ):
                exited: bool = True
        player: Player = Player(
            name=names[index],
            assistant=AssistantRole.UNKNOWN,
            is_myself=(detection.found and index == self_index),
            has_exited=exited,
            bidding_history=history,
            instrument_history=(0, 0, 0, 0, 0, 0),
        )
        players.append(player)

    issues.append("assistant: 局内画面未提供可映射的官方角色名（置 UNKNOWN）")

    return RoundHudObservation(
        round_no=round_no,
        buff=buff,
        box=box,
        venue=venue,
        assistant=AssistantRole.UNKNOWN,
        system_estimate=estimate.value if estimate.ok else 0,
        assets=assets.value if assets.ok else 0,
        countdown_seconds=countdown.value if countdown.ok else 0,
        players=tuple(players),
        infos=infos,
        display_mode=display_mode,
        history_complete=history_complete,
        revealed_bids=revealed_bids,
        overlay=overlay,
        issues=tuple(issues),
    )


def _read_bare_amount(ctx: _ReadContext, region: OcrRegion) -> _IntRead:
    """只含数字的字段：全图 token 优先（rec-only 可能截断，如 5,200,00），再 rec。"""
    full_text: str = ctx.full_text(region)
    rec_text: str = compact_text(ctx.rec(region))
    for text in (full_text, rec_text):
        if not text:
            continue
        try:
            return _IntRead(ok=True, value=parse_money(text))
        except AmountParseError:
            continue
    return _IntRead(ok=False)


def _read_winner(ctx: _ReadContext) -> str:
    full_text: str = ctx.full_text(SETTLEMENT_WINNER_REGION)
    if full_text:
        return full_text
    return compact_text(ctx.rec(SETTLEMENT_WINNER_REGION))


def _read_bonus(ctx: _ReadContext) -> _IntRead:
    """奖励金：全图 token 优先；全图只读到标签（self 拿下时数字 0 漏检）→ rec-only。"""
    full_texts: list[str] = list(ctx.full_texts(SETTLEMENT_BONUS_REGION))
    has_label: bool = any("奖励金" in compact_text(text) for text in full_texts)
    if has_label:
        try:
            return _IntRead(ok=True, value=extract_amount_after_label(full_texts, "奖励金获取"))
        except AmountParseError:
            pass
    rec_text: str = ctx.rec(SETTLEMENT_BONUS_REGION)
    if rec_text:
        for label in ("奖励金获取", "奖励金"):
            try:
                return _IntRead(ok=True, value=extract_amount_after_label([rec_text], label))
            except AmountParseError:
                continue
    if has_label:
        try:
            return _IntRead(ok=True, value=extract_amount_after_label(full_texts, "奖励金"))
        except AmountParseError:
            pass
    return _IntRead(ok=False)


def read_settlement_hud(
    image: Image.Image,
    tokens: Sequence[OcrToken],
    ocr: OcrReader,
) -> SettlementHudObservation:
    """读取结算页：胜者、成交价、实际价值、收益、奖励金、估价、资产、帮手。"""
    ctx: _ReadContext = _ReadContext(image=image, tokens=tuple(tokens), ocr=ocr)
    issues: list[str] = []

    winner_name: str = _read_winner(ctx)
    if not winner_name:
        issues.append("winner_name: 未读到")
    deal: _IntRead = _read_bare_amount(ctx, SETTLEMENT_DEAL_REGION)
    if not deal.ok:
        issues.append("deal_price: 未读到")
    actual: _IntRead = _read_bare_amount(ctx, SETTLEMENT_ACTUAL_REGION)
    if not actual.ok:
        issues.append("actual_value: 未读到")
    profit: _IntRead = _read_bare_amount(ctx, SETTLEMENT_PROFIT_REGION)
    if not profit.ok:
        issues.append("profit_loss: 未读到")
    bonus: _IntRead = _read_bonus(ctx)
    if not bonus.ok:
        issues.append("bonus: 未读到")
    estimate: _IntRead = _read_estimate(ctx)
    if not estimate.ok:
        issues.append("system_estimate: 未读到")
    assets: _IntRead = _read_assets(ctx)
    if not assets.ok:
        issues.append("assets: 未读到")

    assistant: AssistantRole = _find_assistant(ctx.full_text(SETTLEMENT_ASSISTANT_REGION))
    if assistant is AssistantRole.UNKNOWN:
        assistant: AssistantRole = _find_assistant(ctx.rec(SETTLEMENT_ASSISTANT_REGION))
    if assistant is AssistantRole.UNKNOWN:
        issues.append("assistant: 未读到")

    if deal.ok and actual.ok and profit.ok:
        expected_profit: int = actual.value - deal.value
        if expected_profit != profit.value:
            issues.append(
                f"profit_loss 与 actual_value-deal_price 不一致："
                f"{profit.value} != {expected_profit}"
            )
    if actual.ok and estimate.ok and actual.value != estimate.value:
        issues.append(
            f"system_estimate({estimate.value}) 与 actual_value({actual.value}) 不一致"
        )

    return SettlementHudObservation(
        winner_name=winner_name,
        deal_price=deal.value if deal.ok else 0,
        actual_value=actual.value if actual.ok else 0,
        profit_loss=profit.value if profit.ok else 0,
        bonus=bonus.value if bonus.ok else 0,
        system_estimate=estimate.value if estimate.ok else 0,
        assets=assets.value if assets.ok else 0,
        assistant=assistant,
        issues=tuple(issues),
    )


def _read_setup_assets(ctx: _ReadContext) -> _IntRead:
    """拍卖主页资产：全图 token 的「我的资产」最可靠（主页 rec-only 会丢首位）。"""
    page_texts: list[str] = [token.text for token in ordered_tokens(ctx.tokens)]
    try:
        value: int = extract_amount_after_label(page_texts, "我的资产")
        return _IntRead(ok=True, value=value)
    except AmountParseError:
        pass
    for region in SETUP_ASSETS_REGIONS:
        rec_text: str = ctx.rec(region)
        if "资产" not in compact_text(rec_text):
            continue
        try:
            return _IntRead(ok=True, value=parse_assets_text(rec_text))
        except AmountParseError:
            continue
    return _IntRead(ok=False)


def _read_setup_instrument_group(
    ctx: _ReadContext, tokens: Sequence[OcrToken]
) -> tuple[InstrumentGroup | None, str]:
    """读取仪器组弹层顶部选中的组合：全图 token 优先，rec-only 重试兜底。

    连续调用时曾观察到一次只靠 rec-only 的顶部标题空读（随后单独重跑又是
    SUPREME）。这里先用全图 token 的顶部选中项，再用最多两次 rec-only 重试。
    不扫描全页：左侧列表里可能同时出现 SUPREME 等枚举名，但当前选中项只有顶部
    标题有证据；读不到就返回 None，不把列表项误当已选组合。
    """
    full_text: str = ctx.full_text(SETUP_GROUP_TOP_REGION)
    group: InstrumentGroup | None = _parse_instrument_group_text(full_text)
    if group is not None:
        return group, full_text
    best_text: str = full_text
    for _ in range(2):
        rec_text: str = compact_text(ctx.rec(SETUP_GROUP_TOP_REGION))
        if rec_text:
            best_text: str = rec_text
        group: InstrumentGroup | None = _parse_instrument_group_text(rec_text)
        if group is not None:
            return group, rec_text
    return None, best_text


def read_setup_hud(
    image: Image.Image,
    tokens: Sequence[OcrToken],
    ocr: OcrReader,
) -> SetupHudObservation:
    """读取拍卖主页及其弹层；确认弹层背景模糊，只判 overlay，不要求其余字段。"""
    token_tuple: tuple[OcrToken, ...] = tuple(tokens)
    ctx: _ReadContext = _ReadContext(image=image, tokens=token_tuple, ocr=ocr)
    overlay: HomeOverlay = classify_home_overlay(token_tuple)

    if overlay in (HomeOverlay.REFILL_CONFIRM, HomeOverlay.START_CONFIRM):
        return SetupHudObservation(
            overlay=overlay,
            venue=None,
            assistant=AssistantRole.UNKNOWN,
            instrument_group=None,
            assets=0,
            issues=(),
        )

    issues: list[str] = []
    assets: _IntRead = _read_setup_assets(ctx)
    if not assets.ok:
        issues.append("assets: 未读到")

    venue: Venue | None = None
    assistant: AssistantRole = AssistantRole.UNKNOWN
    instrument_group: InstrumentGroup | None = None

    if overlay is HomeOverlay.NONE:
        venue: Venue | None = find_current_venue(tokens_compact(token_tuple))
        if venue is None:
            issues.append("venue: 未读到「当前：X场」")
        assistant: AssistantRole = _find_assistant(ctx.full_text(SETUP_ASSISTANT_REGION))
        if assistant is AssistantRole.UNKNOWN:
            assistant: AssistantRole = _find_assistant(tokens_compact(token_tuple))
        if assistant is AssistantRole.UNKNOWN:
            issues.append("assistant: 未读到")
        instrument_group: InstrumentGroup | None = _find_instrument_group_in_tokens(token_tuple)
        if instrument_group is None:
            issues.append("instrument_group: 未读到")
    elif overlay is HomeOverlay.INSTRUMENT_GROUP:
        instrument_group: InstrumentGroup | None
        top_text: str
        instrument_group, top_text = _read_setup_instrument_group(ctx, token_tuple)
        if instrument_group is None:
            if top_text:
                issues.append(
                    f"instrument_group: 顶部选中项 {top_text!r} 不在 InstrumentGroup 枚举中"
                )
            else:
                issues.append("instrument_group: 未读到顶部选中项")

    return SetupHudObservation(
        overlay=overlay,
        venue=venue,
        assistant=assistant,
        instrument_group=instrument_group,
        assets=assets.value if assets.ok else 0,
        issues=tuple(issues),
    )


def _report_row_anchors(tokens: Sequence[OcrToken]) -> list[int]:
    """举报按钮（或 UID 行）的 y 中心 → 自上而下 3 行的锚点。"""
    button_centers: list[int] = []
    uid_centers: list[int] = []
    for token in ordered_tokens(tokens):
        text: str = compact_text(token.text)
        center: int = int(token.center_y)
        if "举报" in text and 120 <= center <= 900:
            button_centers.append(center)
        if "uid" in text.lower() and 120 <= center <= 900:
            uid_centers.append(center)
    anchors: list[int] = sorted(button_centers)
    # 举报按钮是首选锚点；若某行按钮漏检但 UID 还在，就用 UID 行补上。
    for center in sorted(uid_centers):
        covered: bool = False
        for anchor in anchors:
            if abs(center - anchor) <= 40:
                covered: bool = True
                break
        if not covered:
            anchors.append(center)
    anchors.sort()
    deduped: list[int] = []
    for anchor in anchors:
        if not deduped or anchor - deduped[-1] > 40:
            deduped.append(anchor)
    return deduped


def _extract_uid_digits(text: str) -> str:
    compact: str = compact_text(text)
    match: re.Match[str] | None = _UID_DIGITS_RE.search(compact.upper())
    if match is not None:
        return match.group(1)
    fallback: re.Match[str] | None = _PLAIN_DIGITS_RE.search(compact)
    if fallback is not None:
        return fallback.group(1)
    return ""


def _read_report_uid(ctx: _ReadContext, anchor: int) -> str:
    band: OcrRegion = OcrRegion(1050, anchor - 50, 1600, anchor + 55)
    digits: str = _extract_uid_digits(ctx.full_text(band))
    if digits:
        return digits
    rec_text: str = ctx.rec(OcrRegion(1240, anchor - 30, 1530, anchor + 25))
    return _extract_uid_digits(rec_text)


def _read_report_name(ctx: _ReadContext, anchor: int, tokens: Sequence[OcrToken]) -> str:
    """名字区域：按技能徽章左边缘动态收窄，尽量不把技能名并进昵称。"""
    band_y0: int = anchor - 45
    band_y1: int = anchor + 35
    badge_x0: int = -1
    for token in ordered_tokens(tokens):
        if not band_y0 <= token.center_y <= band_y1:
            continue
        text: str = compact_text(token.text)
        if text and "举报" in text:
            continue
        if text and "uid" in text.lower():
            continue
        if token.x0 < 420 or token.x0 > 800:
            continue
        if badge_x0 < 0 or token.x0 < badge_x0:
            badge_x0: int = token.x0
    right: int = 620
    if badge_x0 >= 0:
        right: int = max(450, min(620, badge_x0 - 20))
    name: str = compact_text(ctx.rec(OcrRegion(300, band_y0, right, band_y1)))
    if name:
        return name
    region: OcrRegion = OcrRegion(300, band_y0, right, band_y1)
    full_name: str = ctx.full_text(region)
    if full_name:
        return full_name
    # 最后兜底：宽框 rec-only（可能连技能名，如“入慧眼识珍”）。
    return compact_text(ctx.rec(OcrRegion(300, band_y0, 620, band_y1)))


def _read_report_level(ctx: _ReadContext, anchor: int) -> _IntRead:
    """等级圆标：非 0 读一次即可；“0=已退出”必须同一框独立重读仍为数字 0。"""
    attempts: tuple[OcrRegion, ...] = (
        OcrRegion(165, anchor + 10, 230, anchor + 70),
        OcrRegion(160, anchor + 13, 240, anchor + 73),
        OcrRegion(150, anchor + 5, 260, anchor + 85),
    )
    for region in attempts:
        text: str = ctx.rec(region)
        try:
            value: int = parse_level_text(text)
        except ValueError:
            continue
        if value != 0:
            return _IntRead(ok=True, value=value)
        # 0 在 P2 语义里就是“已退出”：必须独立再读一次仍是数字 0 才采信。
        confirm_text: str = ctx.rec(region)
        try:
            confirmed: int = parse_level_text(confirm_text)
        except ValueError:
            continue
        if confirmed == 0:
            return _IntRead(ok=True, value=0)
    return _IntRead(ok=False)


def read_report_hud(
    image: Image.Image,
    tokens: Sequence[OcrToken],
    ocr: OcrReader,
) -> ReportHudObservation:
    """读取举报界面（对手列表 3 行，不含自己）：UID / 昵称 / 等级。"""
    token_tuple: tuple[OcrToken, ...] = tuple(tokens)
    ctx: _ReadContext = _ReadContext(image=image, tokens=token_tuple, ocr=ocr)
    issues: list[str] = []
    anchors: list[int] = _report_row_anchors(token_tuple)
    if not anchors:
        return ReportHudObservation(
            rows=(),
            issues=("report: 未找到行锚点（举报按钮/UID）",),
        )
    if len(anchors) != 3:
        issues.append(f"report: 识别到 {len(anchors)} 行（预期 3 行对手，不含自己）")
    rows: list[ReportRowObservation] = []
    for anchor in anchors:
        uid: str = _read_report_uid(ctx, anchor)
        if not uid:
            issues.append(f"report[row@{anchor}]: UID 未读到")
        name: str = _read_report_name(ctx, anchor, token_tuple)
        if not name:
            issues.append(f"report[row@{anchor}]: 昵称未读到")
        level: _IntRead = _read_report_level(ctx, anchor)
        if not level.ok:
            issues.append(f"report[row@{anchor}]: 等级未读到")
        rows.append(
            ReportRowObservation(
                uid=uid,
                name=name,
                level=level.value if level.ok else 0,
                level_read_ok=level.ok,
            )
        )
    return ReportHudObservation(rows=tuple(rows), issues=tuple(issues))


def _image_digest(image: Image.Image) -> str:
    payload: bytes = f"{image.width}x{image.height}:{image.mode}:".encode("ascii")
    payload: bytes = payload + image.tobytes()
    return hashlib.blake2b(payload, digest_size=16).hexdigest()


class ReadOnlyInterpreter:
    """一次调用完成 OCR → 页面分类 → 对应 HUD 的只读解释器。

    - 输入必须是 1920×1080 的 PIL RGB 客户区图（不做缩放/归一化）；
    - 按图像字节摘要缓存最近几张图的全图 OCR token（LRU，最多 4 张）：
      相同图重复/交替 interpret 不再重复全图 OCR；
    - 绝不点击、不滚动、不等待结果。
    """

    _TOKEN_CACHE_SIZE: int = 4

    def __init__(self, ocr: OcrReader | None = None) -> None:
        self._ocr: OcrReader = ocr if ocr is not None else RapidOcrReader()
        self._lock: threading.Lock = threading.Lock()
        self._token_cache: OrderedDict[str, tuple[OcrToken, ...]] = OrderedDict()

    def interpret(self, image: Image.Image) -> ScreenRead:
        """识别一帧 1920×1080 图；对应页面之外 HUD 字段为 None。"""
        if not isinstance(image, Image.Image):
            raise TypeError(f"interpret 需要 PIL.Image.Image：{type(image).__name__}")
        if image.size != (DESIGN_WIDTH, DESIGN_HEIGHT):
            raise ValueError(
                f"ReadOnlyInterpreter 只接受 1920×1080 客户区图，实际 "
                f"{image.size[0]}×{image.size[1]}"
            )
        with self._lock:
            digest: str = _image_digest(image)
            tokens: tuple[OcrToken, ...]
            cached: tuple[OcrToken, ...] | None = self._token_cache.get(digest)
            if cached is not None:
                self._token_cache.move_to_end(digest)
                tokens: tuple[OcrToken, ...] = cached
            else:
                tokens: tuple[OcrToken, ...] = self._ocr.read_image(image)
                self._token_cache[digest] = tokens
                while len(self._token_cache) > self._TOKEN_CACHE_SIZE:
                    self._token_cache.popitem(last=False)
            page: PageMatch = classify_page(tokens)
            issues: list[str] = []
            round_hud: RoundHudObservation | None = None
            setup_hud: SetupHudObservation | None = None
            settlement_hud: SettlementHudObservation | None = None
            report_hud: ReportHudObservation | None = None
            if page.page is PageKind.AUCTION_ROUND:
                round_hud: RoundHudObservation | None = read_round_hud(
                    image, tokens, self._ocr, page=page
                )
                issues.extend(round_hud.issues)
            elif page.page is PageKind.AUCTION_HOME:
                setup_hud: SetupHudObservation | None = read_setup_hud(
                    image, tokens, self._ocr
                )
                issues.extend(setup_hud.issues)
            elif page.page is PageKind.AUCTION_SETTLEMENT:
                settlement_hud: SettlementHudObservation | None = read_settlement_hud(
                    image, tokens, self._ocr
                )
                issues.extend(settlement_hud.issues)
            elif page.page is PageKind.REPORT:
                report_hud: ReportHudObservation | None = read_report_hud(
                    image, tokens, self._ocr
                )
                issues.extend(report_hud.issues)
            elif page.page is PageKind.UNKNOWN:
                issues.append("page: UNKNOWN（未匹配到任何页面特征）")
            return ScreenRead(
                page=page,
                tokens=tokens,
                round_hud=round_hud,
                setup_hud=setup_hud,
                settlement_hud=settlement_hud,
                report_hud=report_hud,
                issues=tuple(issues),
            )
