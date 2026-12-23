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
    InstrumentId,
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
    INSTRUMENT_UI_LABELS,
    BidAmountHudObservation,
    InfoParseResult,
    InstrumentPanelObservation,
    InstrumentPanelRow,
    RevealedBid,
    RevealedBidKind,
    RoundDisplayMode,
    RoundHudObservation,
    instrument_id_from_ui_text,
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
    parse_estimate_number,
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
    "INSTRUMENT_UI_LABELS",
    "instrument_id_from_ui_text",
    "InstrumentPanelRow",
    "InstrumentPanelObservation",
    "BidAmountHudObservation",
    "SettlementHudObservation",
    "SetupHudObservation",
    "ReportRowObservation",
    "ReportHudObservation",
    "ScreenRead",
    "read_round_hud",
    "read_settlement_hud",
    "read_setup_hud",
    "read_report_hud",
    "read_bid_amount_hud",
    "read_instrument_panel_hud",
    "ReadOnlyInterpreter",
    "parse_info_observations",
    "parse_info_statement",
    "parse_info_window",
    "merge_info_observations",
]

# ---------------------------------------------------------------------------
# 1080p 固定区域（来自对 35 张截图的核对；见 docs/游戏规则.md §9）
# ---------------------------------------------------------------------------

# 只裁「当前估价」的数字部分，不含“当前估价：”标签；右沿可能带入背景装饰字，
# 由 parse_estimate_number 只取开头合法金额。2026-12-23 按实机截图微调。
ESTIMATE_REGION: OcrRegion = OcrRegion(1620, 145, 1840, 195)
ASSETS_REGION: OcrRegion = OcrRegion(1400, 25, 1880, 105)
COUNTDOWN_REGION: OcrRegion = OcrRegion(880, 50, 1045, 110)
BUFF_REGION: OcrRegion = OcrRegion(840, 920, 1120, 980)
BOX_REGION: OcrRegion = OcrRegion(740, 980, 1190, 1045)

# 出价输入层金额框（1080p）：精确金额行与空输入「可输入范围」提示所在行。
# 上方「推荐出价参考：150,000」在 y≈649..676，下方绿色 K/M 缩写行在 y≈806..837；
# 两者都不得当精确金额（token 区域额外覆盖缩写行以便识别并拒绝只读到的缩写）。
BID_AMOUNT_REGION: OcrRegion = OcrRegion(1140, 735, 1500, 845)
# rec-only 兜底只读精确金额/空位提示这一行（不含下方缩写行）。
BID_AMOUNT_REC_REGION: OcrRegion = OcrRegion(1140, 735, 1500, 804)

# 仪器组弹层右侧清单区（行标题与右侧「已使用」标记）。
INSTRUMENT_PANEL_REGION: OcrRegion = OcrRegion(560, 275, 1100, 905)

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
# 历史槽局部 rec-only 只截纯黑底数值条本身，不带上方的藏品格下缘、槽号列及下方
# 暗边。整行 85×50 直接 rec-only 时，无文字检测框的识别模型会把「0」读成「1」
# （2026-12-21 22:44 实机，score 仅 0.23185；全图 token 0 为 0.99958）。
# 五个黑色数值条连通框实测为 x=146+78*col..214+78*col（68px 宽）、
# y=行带顶+16..+36（20px 高）。正好切在圆角/抗锯齿边缘会读成「0)」，四边各
# 内缩 1px 后为 66×18（[147,213)×[457,475) 对应第 2 行第 1 列），读回干净的 0。
_HISTORY_VALUE_COL_LEFT: int = 146
_HISTORY_VALUE_COL_STEP: int = 78
_HISTORY_VALUE_COL_WIDTH: int = 68
_HISTORY_VALUE_TOP_OFFSET: int = 16
_HISTORY_VALUE_HEIGHT: int = 20
_HISTORY_VALUE_TRIM_PX: int = 1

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
_EXACT_INT_AMOUNT_RE: re.Pattern[str] = re.compile(
    r"^(?:0|[1-9]\d*|[1-9]\d{0,2}(?:,\d{3})+)$"
)
_ABBREVIATED_AMOUNT_RE: re.Pattern[str] = re.compile(r"^(?:0|[1-9]\d*)(?:\.\d+)?[KkMm]$")


def _is_abbreviated_history_text(text: str) -> bool:
    """历史槽原文是否为游戏正式展示的 K/M 近似金额（非精确整数）。"""
    return (
        _ABBREVIATED_AMOUNT_RE.fullmatch(compact_text(text).strip("。."))
        is not None
    )
_BID_AMOUNT_RANGE_MARKER: str = "可输入范围"
_BID_EMPTY_HINT_RE: re.Pattern[str] = re.compile(
    r"^可输入范围0?[~～\-—–](?:\d{1,3}(?:,\d{3})+|\d{1,3})(?:\.\d+)?$"
)
_ASSETS_LABEL: str = "我的资产"
_INSTRUMENT_PLACEHOLDER_MARKER: str = "请选择仪器"
_INSTRUMENT_PANEL_USED_MARKER: str = "已使用"
_INSTRUMENT_PANEL_HEADER: str = "内含下列仪器"
_INSTRUMENT_PANEL_REFILL_TEXT: str = "一键补全"

# P4 仪器清单每行的「已使用」视觉徽标区域（相对仪器行标题中心）。
# 实测（2026-12-20）：已使用行徽标区暗像素占比 ≈0.89、平均亮度≈70；
# 未使用行同区域纯背景暗像素占比 0.00、平均亮度≈176。用像素状态独立核对
# OCR：不能仅凭“没读到已使用文字”就推定该行可用（OCR 可能漏掉徽标文字）。
_INSTRUMENT_BADGE_X0: int = 960
_INSTRUMENT_BADGE_X1: int = 1065
_INSTRUMENT_BADGE_TOP_OFFSET: int = -36
_INSTRUMENT_BADGE_BOTTOM_OFFSET: int = 4
_INSTRUMENT_BADGE_DARK_LUMA: float = 120.0
_INSTRUMENT_BADGE_BRIGHT_LUMA: float = 150.0
_INSTRUMENT_BADGE_USED_FRACTION: float = 0.35
_INSTRUMENT_BADGE_UNUSED_FRACTION: float = 0.70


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
    """拍卖主页（含会场选择/仪器组/确认弹层）的结构化观测。

    - ``instrument_group_absent_confirmed=True`` 表示主页正常显示「请选择仪器
      组合」占位，确认当前未装备仪器组（``instrument_group=None`` 是正常状态，
      不是没读到）；为 False 且 ``instrument_group=None`` 才是未读到/无法确认。
    - ``instrument_panel`` 仅在 ``overlay=INSTRUMENT_GROUP`` 时填充，给出可见
      仪器行、同行「已使用」归属与（完整时的）可用仪器；不完整/未知组时
      ``available_instrument_ids`` 恒为空且 ``complete=False``。
    """

    overlay: HomeOverlay
    venue: Venue | None
    assistant: AssistantRole
    instrument_group: InstrumentGroup | None
    assets: int
    issues: tuple[str, ...] = ()
    instrument_group_absent_confirmed: bool = False
    instrument_panel: InstrumentPanelObservation | None = None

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
        if not isinstance(self.instrument_group_absent_confirmed, bool):
            raise ValueError("SetupHudObservation.instrument_group_absent_confirmed 必须是 bool")
        if self.instrument_panel is not None and not isinstance(
            self.instrument_panel, InstrumentPanelObservation
        ):
            raise ValueError(f"非法 instrument_panel：{self.instrument_panel!r}")


@dataclass(frozen=True, slots=True)
class ScreenRead:
    """一次只读解释的完整结果；对应页面之外 HUD 字段为 None。

    ``bid_amount_hud`` 仅在回合页且 ``round_hud.overlay=BID_ENTRY`` 时填充；
    仪器面板观测在 ``setup_hud.instrument_panel``（或直接调
    ``read_instrument_panel_hud``）。
    """

    page: PageMatch
    tokens: tuple[OcrToken, ...]
    round_hud: RoundHudObservation | None = None
    setup_hud: SetupHudObservation | None = None
    settlement_hud: SettlementHudObservation | None = None
    report_hud: ReportHudObservation | None = None
    issues: tuple[str, ...] = ()
    bid_amount_hud: BidAmountHudObservation | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.page, PageMatch):
            raise ValueError("ScreenRead.page 必须是 PageMatch")
        if not isinstance(self.tokens, tuple):
            raise ValueError("ScreenRead.tokens 必须是 tuple")
        if not isinstance(self.issues, tuple):
            raise ValueError("ScreenRead.issues 必须是 tuple")
        if self.bid_amount_hud is not None and not isinstance(
            self.bid_amount_hud, BidAmountHudObservation
        ):
            raise ValueError(f"非法 bid_amount_hud：{self.bid_amount_hud!r}")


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
class _BidAmountRead:
    """出价金额内部读取结果；issue 非空说明为何不能采信。"""

    read_ok: bool
    amount: int = 0
    empty: bool = False
    issue: str = ""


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


@dataclass(frozen=True, slots=True)
class _DarkRankPillRead:
    """“天黑了”R2+ 历史槽里的彩色名次药丸读取结果。

    ``found=True`` 表示已经在槽位下半部找到足够宽的彩色药丸；此后即使数字
    没识别出来，调用方也不得退回 rec-only 猜值（会把红底「1」误读成 0）。
    """

    found: bool
    value: HistoryValue = HistoryValue(ok=False)


_RANK_PILL_MIN_SATURATION: int = 45
_RANK_PILL_MIN_CHANNEL: int = 70
_RANK_PILL_ROW_FRACTION: float = 0.30
_RANK_PILL_MIN_HEIGHT: int = 8
_RANK_PILL_MAX_HEIGHT: int = 28
_RANK_PILL_MIN_WIDTH: int = 20
_RANK_PILL_MIN_ASPECT: float = 2.5
_RANK_PILL_WHITE_MIN: int = 130
_RANK_PILL_WHITE_MAX_SATURATION: int = 50
_RANK_PILL_MIN_GLYPH_PIXELS: int = 12


def _read_estimate(ctx: _ReadContext) -> _IntRead:
    """只读「当前估价」数字区域；rec-only 失败时用同区域已检出的 token 兜底。

    不再匹配“估价”标签（数字区域不含标签）；只取第一段合法金额，区域边缘
    带入的背景装饰字忽略。
    """
    rec_text: str = ctx.rec(ESTIMATE_REGION)
    if rec_text:
        try:
            return _IntRead(ok=True, value=parse_estimate_number(rec_text))
        except AmountParseError:
            pass
    full_texts: list[str] = list(ctx.full_texts(ESTIMATE_REGION))
    if full_texts:
        try:
            return _IntRead(
                ok=True, value=parse_estimate_number("".join(full_texts))
            )
        except AmountParseError:
            pass
    return _IntRead(ok=False)


def _vertical_overlap_ratio(first: OcrToken, second: OcrToken) -> float:
    """两个 token 纵向重叠占较矮者高度的比例（同行关联用）。"""
    overlap: int = min(first.y1, second.y1) - max(first.y0, second.y0)
    if overlap <= 0:
        return 0.0
    min_height: int = max(1, min(first.y1 - first.y0, second.y1 - second.y0))
    return overlap / min_height


def _parse_exact_int_token(text: str) -> _IntRead:
    """整段必须是精确非负整数金额（千分位正确或纯数字），缩写/负数/小数拒绝。"""
    literal: str = compact_text(text).strip("。.")
    if _EXACT_INT_AMOUNT_RE.fullmatch(literal) is None:
        return _IntRead(ok=False)
    return _IntRead(ok=True, value=int(literal.replace(",", "")))


def _read_assets_from_label_tokens(tokens: Sequence[OcrToken]) -> _IntRead:
    """按「我的资产」标签同排空间关联右侧最近的精确整数金额 token。

    不依赖 token 阅读顺序，也不要求紧邻：中间夹「低保金」等非金额 token 仍可读。
    「推荐出价参考：150,000」「可输入范围0~…」不是整段纯整数，绝不当资产；同一
    标签找不到唯一最近候选时 fail-closed（返回 ok=False），交给 rec-only 兜底。
    """
    ordered: tuple[OcrToken, ...] = ordered_tokens(tokens)
    labels: list[OcrToken] = []
    for token in ordered:
        if _ASSETS_LABEL in compact_text(token.text):
            labels.append(token)
    if len(labels) != 1:
        return _IntRead(ok=False)
    label: OcrToken = labels[0]
    label_text: str = compact_text(label.text)
    tail_start: int = label_text.find(_ASSETS_LABEL) + len(_ASSETS_LABEL)
    tail: str = label_text[tail_start:].lstrip(":：").rstrip("。.")
    if tail:
        # 标签与金额合成同一个 token（如「我的资产 228,251,331」）。
        inline_read: _IntRead = _parse_exact_int_token(tail)
        if inline_read.ok:
            return inline_read
    candidates: list[tuple[int, int]] = []
    for token in ordered:
        if token is label:
            continue
        if token.x0 < label.x1 - 4:
            continue
        if _vertical_overlap_ratio(label, token) < 0.5:
            continue
        token_read: _IntRead = _parse_exact_int_token(token.text)
        if not token_read.ok:
            continue
        candidates.append((token.x0 - label.x1, token_read.value))
    if not candidates:
        return _IntRead(ok=False)
    candidates.sort(key=lambda candidate: (candidate[0], candidate[1]))
    best_distance: int = candidates[0][0]
    nearest_values: list[int] = []
    for distance, value in candidates:
        if distance == best_distance:
            nearest_values.append(value)
    if len(nearest_values) != 1:
        return _IntRead(ok=False)
    return _IntRead(ok=True, value=nearest_values[0])


def _read_assets(ctx: _ReadContext) -> _IntRead:
    """回合/结算页的「我的资产」；rec-only 优先，全图 token 同行关联兜底。"""
    rec_text: str = ctx.rec(ASSETS_REGION)
    if "资产" in compact_text(rec_text):
        try:
            return _IntRead(ok=True, value=parse_assets_text(rec_text))
        except AmountParseError:
            pass
    token_read: _IntRead = _read_assets_from_label_tokens(ctx.tokens)
    if token_read.ok:
        return token_read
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


def _history_value_region(row_index: int, col_index: int) -> OcrRegion:
    """历史槽黑色数值条内缩 1px 的紧裁切：只供局部 rec-only / 小字形兜底使用。"""
    row_top: int = HISTORY_ROW_BANDS[row_index][0]
    left: int = _HISTORY_VALUE_COL_LEFT + _HISTORY_VALUE_COL_STEP * col_index
    trim: int = _HISTORY_VALUE_TRIM_PX
    return OcrRegion(
        left + trim,
        row_top + _HISTORY_VALUE_TOP_OFFSET + trim,
        left + _HISTORY_VALUE_COL_WIDTH - trim,
        row_top + _HISTORY_VALUE_TOP_OFFSET + _HISTORY_VALUE_HEIGHT - trim,
    )


def _read_dark_rank_pill(
    image: Image.Image, region: OcrRegion, ocr: OcrReader
) -> _DarkRankPillRead:
    """读取“天黑了”R2+ 槽位下方的彩色名次药丸（蓝3/橙2/红1/绿4）。

    P7 实机 2026-12-20：DARK 的 R2+ 正常槽位不是 ``第N名``，而是
    **彩色圆角药丸 + 白字单个名次**。全图 det 会漏掉青/红等对比度较低的药丸，
    rec-only 又把红底「1」读成 0、把绿底「4」读成 6；旧的“黑底白字”小字形
    兜底也因药丸底色不是黑色而失败。这里只按已观察到的稳定视觉结构：
    高饱和填充行（连续 8..28px）、药丸宽高比 >=2.5、内部清晰白字，
    重建为黑字白底放大 48px 后 rec-only。只接受 1..4 的名次；
    找不到药丸时让调用方保留原有标准/退出槽读取路径。
    """
    if image.size != (DESIGN_WIDTH, DESIGN_HEIGHT):
        return _DarkRankPillRead(found=False)
    crop: Image.Image = image.crop(
        (region.x0, region.y0, region.x1, region.y1)
    ).convert("RGB")
    arr: np.ndarray = np.asarray(crop, dtype=np.int16)
    height, width = arr.shape[:2]
    if height < 20 or width < 20:
        return _DarkRankPillRead(found=False)

    high: np.ndarray = arr.max(axis=2)
    low: np.ndarray = arr.min(axis=2)
    colored: np.ndarray = ((high - low) >= _RANK_PILL_MIN_SATURATION) & (
        high >= _RANK_PILL_MIN_CHANNEL
    )
    row_fraction: np.ndarray = colored.mean(axis=1)
    colored_rows: np.ndarray = np.where(row_fraction >= _RANK_PILL_ROW_FRACTION)[0]
    if colored_rows.size < _RANK_PILL_MIN_HEIGHT:
        return _DarkRankPillRead(found=False)

    groups: list[tuple[int, int]] = []
    start: int = int(colored_rows[0])
    previous: int = start
    for raw_y in colored_rows[1:]:
        y: int = int(raw_y)
        if y != previous + 1:
            groups.append((start, previous + 1))
            start = y
        previous = y
    groups.append((start, previous + 1))

    best: tuple[int, int, int, int, int] | None = None
    for group_y0, group_y1 in groups:
        pill_height: int = group_y1 - group_y0
        if not _RANK_PILL_MIN_HEIGHT <= pill_height <= _RANK_PILL_MAX_HEIGHT:
            continue
        band: np.ndarray = colored[group_y0:group_y1]
        col_fraction: np.ndarray = band.mean(axis=0)
        xs: np.ndarray = np.where(col_fraction >= 0.5)[0]
        if xs.size == 0:
            continue
        pill_x0: int = int(xs[0])
        pill_x1: int = int(xs[-1]) + 1
        pill_width: int = pill_x1 - pill_x0
        if pill_width < _RANK_PILL_MIN_WIDTH:
            continue
        if pill_width < pill_height * _RANK_PILL_MIN_ASPECT:
            continue
        area: int = pill_width * pill_height
        if best is None or area > best[0]:
            best = (area, pill_x0, group_y0, pill_x1, group_y1)
    if best is None:
        return _DarkRankPillRead(found=False)

    _, pill_x0, pill_y0, pill_x1, pill_y1 = best
    inner: np.ndarray = arr[
        pill_y0 + 2 : pill_y1 - 2,
        pill_x0 + 3 : pill_x1 - 3,
    ]
    if inner.shape[0] < 6 or inner.shape[1] < 8:
        return _DarkRankPillRead(found=True)
    inner_sat: np.ndarray = inner.max(axis=2) - inner.min(axis=2)
    white: np.ndarray = (inner.min(axis=2) >= _RANK_PILL_WHITE_MIN) & (
        inner_sat <= _RANK_PILL_WHITE_MAX_SATURATION
    )
    glyph_ys, glyph_xs = np.where(white)
    if glyph_xs.size < _RANK_PILL_MIN_GLYPH_PIXELS:
        return _DarkRankPillRead(found=True)
    glyph: np.ndarray = white[
        int(glyph_ys.min()) : int(glyph_ys.max()) + 1,
        int(glyph_xs.min()) : int(glyph_xs.max()) + 1,
    ]
    if glyph.shape[0] < 8 or glyph.shape[1] < 2:
        return _DarkRankPillRead(found=True)

    glyph_img: Image.Image = Image.fromarray(
        np.where(glyph, 0, 255).astype("uint8")
    )
    target_height: int = 48
    target_width: int = max(
        1, int(round(glyph_img.width * target_height / glyph_img.height))
    )
    resized: Image.Image = glyph_img.resize(
        (target_width, target_height), Image.Resampling.LANCZOS
    )
    pad: int = 8
    canvas: Image.Image = Image.new(
        "L", (target_width + 2 * pad, target_height + 2 * pad), 255
    )
    canvas.paste(resized, (pad, pad))
    text: str = ocr.read_region(
        canvas.convert("RGB"), OcrRegion(0, 0, canvas.width, canvas.height)
    )
    parsed: HistoryValue = parse_history_value(text, allow_small_int=True)
    if not parsed.ok or not 1 <= parsed.value <= 4:
        return _DarkRankPillRead(found=True)
    return _DarkRankPillRead(
        found=True,
        value=HistoryValue(ok=True, value=parsed.value, is_rank=True),
    )


def _read_history_glyph_value(
    image: Image.Image, region: OcrRegion, ocr: OcrReader
) -> HistoryValue:
    """历史槽极小数字兜底：抠出黑底白字药丸内的白色字形，反色放大后 rec-only。

    P7 实机：合法最小出价「1」仅约 4×13 px，全图 det 直接漏掉，普通 rec-only 把
    它读成 C/0/8。这里不猜：只接受暗色药丸内清晰白字的紧致字形，重构成普通
    黑字白底、高度放大到 48px 后再交给同款 rec 模型；仍无法严格解析则 fail-closed。
    """
    if image.size != (DESIGN_WIDTH, DESIGN_HEIGHT):
        return HistoryValue(ok=False)
    crop: Image.Image = image.crop(
        (region.x0, region.y0, region.x1, region.y1)
    ).convert("L")
    arr: np.ndarray = np.asarray(crop, dtype=np.int16)
    height, width = arr.shape
    if height < 12 or width < 20:
        return HistoryValue(ok=False)
    dark_rows: np.ndarray = (arr < 60).mean(axis=1)
    groups: list[tuple[int, int]] = []
    start: int | None = None
    for y in range(height):
        if dark_rows[y] >= 0.35 and start is None:
            start = y
        elif dark_rows[y] < 0.35 and start is not None:
            groups.append((start, y))
            start = None
    if start is not None:
        groups.append((start, height))
    best_glyph: np.ndarray | None = None
    best_count: int = 0
    for y0, y1 in groups:
        if y1 - y0 < 10:
            continue
        band: np.ndarray = arr[y0:y1]
        dark_cols: np.ndarray = (band < 60).mean(axis=0) >= 0.5
        dark_x: np.ndarray = np.where(dark_cols)[0]
        if len(dark_x) < 10:
            continue
        # 白字会把药丸的暗列分成左右两段；用整体最左/最右暗列作为药丸范围。
        x0 = int(dark_x[0])
        x1 = int(dark_x[-1]) + 1
        if x1 - x0 < 20 or x1 - x0 > width - 4:
            continue
        inner: np.ndarray = band[:, x0 + 2 : x1 - 2]
        if inner.shape[1] < 12:
            continue
        bright: np.ndarray = inner > 140
        # 去掉药丸上下边缘的白色描边，只看内部字形。
        edge = min(3, max(1, inner.shape[0] // 6))
        bright[:edge, :] = False
        bright[-edge:, :] = False
        ys, xs = np.where(bright)
        if len(xs) < 5:
            continue
        glyph = bright[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
        if glyph.shape[0] < 6 or glyph.shape[1] < 2:
            continue
        count = int(glyph.sum())
        if count > best_count:
            best_glyph = glyph
            best_count = count
    if best_glyph is None:
        return HistoryValue(ok=False)
    glyph_img: Image.Image = Image.fromarray(
        np.where(best_glyph, 0, 255).astype("uint8")
    )
    target_height: int = 48
    target_width: int = max(
        1, int(round(glyph_img.width * target_height / glyph_img.height))
    )
    resized: Image.Image = glyph_img.resize(
        (target_width, target_height), Image.Resampling.LANCZOS
    )
    pad: int = 8
    canvas: Image.Image = Image.new(
        "L", (target_width + 2 * pad, target_height + 2 * pad), 255
    )
    canvas.paste(resized, (pad, pad))
    text: str = ocr.read_region(
        canvas.convert("RGB"), OcrRegion(0, 0, canvas.width, canvas.height)
    )
    return parse_history_value(text, allow_small_int=True)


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
                value_region: OcrRegion = _history_value_region(
                    row_index, col_index
                )
                full_text: str = ctx.full_text(region)
                rec_text: str = ctx.rec(value_region)
                full_value: HistoryValue = parse_history_value(
                    full_text, allow_small_int=True
                )
                rec_value: HistoryValue = parse_history_value(
                    rec_text, allow_small_int=True
                )
                chosen: HistoryValue = full_value
                handled_by_rank_pill: bool = False
                if buff is FieldBuff.DARK:
                    # “天黑了”R2+ 的历史槽是彩色名次药丸（不是金额）。药丸上的
                    # 单个数字全图 det 经常漏检，rec-only 又会把 1 读成 0/6；
                    # 找到药丸后只信药丸取出的名次，不再退回 rec-only 猜。
                    rank_read: _DarkRankPillRead = _read_dark_rank_pill(
                        ctx.image, region, ctx.ocr
                    )
                    if rank_read.found:
                        handled_by_rank_pill = True
                        if rank_read.value.ok:
                            if (
                                full_value.ok
                                and full_value.value != rank_read.value.value
                            ):
                                history_complete = False
                                issues.append(
                                    f"history[{row_index + 1}][{col_index + 1}]: "
                                    f"全图({full_value.value})与彩色名次药丸"
                                    f"({rank_read.value.value})不一致，"
                                    "采用彩色名次药丸"
                                )
                            chosen = rank_read.value
                        else:
                            history_complete = False
                            issues.append(
                                f"history[{row_index + 1}][{col_index + 1}]: "
                                "彩色名次药丸未读到合法名次"
                            )
                            chosen = HistoryValue(ok=False)
                if not handled_by_rank_pill:
                    if not full_value.ok:
                        # 全图漏掉的极小数字：先尝试像素隔离字形；失败才退回局部读出。
                        glyph_value: HistoryValue = _read_history_glyph_value(
                            ctx.image, value_region, ctx.ocr
                        )
                        if glyph_value.ok:
                            chosen = glyph_value
                        elif rec_value.ok:
                            chosen = rec_value
                    elif full_value.ok and rec_value.ok:
                        same: bool = (
                            full_value.value == rec_value.value
                            and full_value.is_rank == rec_value.is_rank
                        )
                        if not same:
                            # K/M 缩写是游戏对历史出价的正式展示（如 1.01M / 888.89K），
                            # 本身只保留有限精度；rec-only 小区域常丢前导数字（P7 实机：
                            # 全图 1.01M、888.89K；局部 1.0M、88.89K）。全图 token 对这类
                            # 小字明显更可信，且 P2 模型只把历史金额当“近似出价”使用；
                            # 因此全图成功解析为 K/M 缩写时，不因局部不一致否掉历史完整。
                            if _is_abbreviated_history_text(full_text):
                                pass
                            else:
                                # 非缩写槽全图/局部不一致时用黑底白字药丸的像素字形
                                # 当仲裁：实机「0」全图正确、局部 rec-only 每次都读成
                                # 「1」，字形重建读回 0；全图漏掉的极小「1」也走同一
                                # 判据。只有复核结果支持其中一方才放行，否则仍拒绝。
                                glyph_value: HistoryValue = _read_history_glyph_value(
                                    ctx.image, value_region, ctx.ocr
                                )
                                full_matches_glyph: bool = (
                                    glyph_value.ok
                                    and glyph_value.value == full_value.value
                                    and glyph_value.is_rank == full_value.is_rank
                                )
                                rec_matches_glyph: bool = (
                                    glyph_value.ok
                                    and glyph_value.value == rec_value.value
                                    and glyph_value.is_rank == rec_value.is_rank
                                )
                                if full_matches_glyph:
                                    chosen = full_value
                                elif rec_matches_glyph:
                                    chosen = rec_value
                                else:
                                    history_complete = False
                                    issues.append(
                                        f"history[{row_index + 1}][{col_index + 1}]: "
                                        f"全图({full_value.value})与局部({rec_value.value})不一致，"
                                        "像素字形复核未能确认"
                                    )
                if chosen.ok:
                    histories[row_index][col_index] = chosen.value
                elif not handled_by_rank_pill:
                    history_complete = False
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
    """拍卖主页资产：先按「我的资产」同行空间关联；rec-only 兜底。

    当前真实截图里「我的资产」与金额之间会夹「低保金」token，P3 的紧邻
    ``extract_amount_after_label`` 因此失败把资产读成 0。这里改用坐标：同一行
    右侧最近的精确整数 token 才是资产；主页 rec-only 会丢首位，只作兜底。
    """
    token_read: _IntRead = _read_assets_from_label_tokens(ctx.tokens)
    if token_read.ok:
        return token_read
    for region in SETUP_ASSETS_REGIONS:
        rec_text: str = ctx.rec(region)
        if "资产" not in compact_text(rec_text):
            continue
        try:
            return _IntRead(ok=True, value=parse_assets_text(rec_text))
        except AmountParseError:
            continue
    return _IntRead(ok=False)


def _has_instrument_placeholder(tokens: Sequence[OcrToken]) -> bool:
    """主页是否显示「请选择仪器组合」占位（确认未装备仪器组）。"""
    return _INSTRUMENT_PLACEHOLDER_MARKER in tokens_compact(tokens)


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


def _tag_belongs_to_row(tag: OcrToken, row: OcrToken) -> bool:
    """「已使用」标记是否与仪器行同行：纵向重叠过半，或标记中心落在行带内。"""
    if _vertical_overlap_ratio(tag, row) >= 0.5:
        return True
    return row.y0 <= tag.center_y <= row.y1


@dataclass(frozen=True, slots=True)
class _BadgeRead:
    """单行“已使用”徽标的像素状态；known=False 表示无法判定。"""

    known: bool
    used: bool


def _read_instrument_badge_pixels(
    image: Image.Image, row_tokens: Sequence[OcrToken]
) -> tuple[_BadgeRead, ...]:
    """逐行检查徽标区域像素，避免仅凭 OCR 漏读“已使用”文字就推定可用。"""
    if image.size != (DESIGN_WIDTH, DESIGN_HEIGHT):
        return tuple(_BadgeRead(known=False, used=False) for _ in row_tokens)
    rgb: np.ndarray = np.asarray(image.convert("RGB"), dtype=np.int16)
    results: list[_BadgeRead] = []
    for row_token in row_tokens:
        center_y: int = int(round(row_token.center_y))
        y0: int = center_y + _INSTRUMENT_BADGE_TOP_OFFSET
        y1: int = center_y + _INSTRUMENT_BADGE_BOTTOM_OFFSET
        x0: int = _INSTRUMENT_BADGE_X0
        x1: int = _INSTRUMENT_BADGE_X1
        if y0 < 0 or y1 > rgb.shape[0] or x0 < 0 or x1 > rgb.shape[1] or y1 <= y0:
            results.append(_BadgeRead(known=False, used=False))
            continue
        patch: np.ndarray = rgb[y0:y1, x0:x1]
        luma: np.ndarray = patch.mean(axis=2)
        dark_fraction: float = float((luma < _INSTRUMENT_BADGE_DARK_LUMA).mean())
        bright_fraction: float = float(
            (luma > _INSTRUMENT_BADGE_BRIGHT_LUMA).mean()
        )
        if dark_fraction >= _INSTRUMENT_BADGE_USED_FRACTION:
            results.append(_BadgeRead(known=True, used=True))
        elif bright_fraction >= _INSTRUMENT_BADGE_UNUSED_FRACTION:
            results.append(_BadgeRead(known=True, used=False))
        else:
            results.append(_BadgeRead(known=False, used=False))
    return tuple(results)


def _resolve_instrument_group(
    title_group: InstrumentGroup | None,
    row_ids: Sequence[InstrumentId | None],
    group_text: str,
) -> tuple[InstrumentGroup | None, list[str]]:
    """由标题 + 右侧仪器行共同确认当前组；滚动面板不能只看顶部可见文字。

    仪器组列表可滚动，顶部 y≈220-300 的“选中组标题”在滚动后会变成可见的
    普通列表项（例如 `...底部.png` 顶部可见“高级品鉴仪器组”，实际右侧仍是
    初级泛用）。因此：有右侧行时，必须由右侧行的映射/顺序与标题互相印证；
    只有完全没有右侧行时才沿用旧的标题读取（兼容 P3 的 rec-only 测试）。
    """
    issues: list[str] = []
    all_mapped: bool = all(row_id is not None for row_id in row_ids)
    mapped: list[InstrumentId] = [
        row_id for row_id in row_ids if row_id is not None
    ]
    candidates: list[InstrumentGroup] = []
    if all_mapped and mapped:
        ids: tuple[InstrumentId, ...] = tuple(mapped)
        for candidate in InstrumentGroup:
            expected: tuple[InstrumentId, ...] = candidate.instruments
            if len(ids) <= len(expected) and ids == expected[: len(ids)]:
                candidates.append(candidate)

    if title_group is not None:
        if not row_ids:
            return title_group, issues
        if all_mapped:
            indices: list[int] = []
            all_in_group: bool = True
            for row_id in mapped:
                if row_id not in title_group.instruments:
                    all_in_group = False
                    break
                indices.append(title_group.instruments.index(row_id))
            if all_in_group and all(
                indices[i] < indices[i + 1] for i in range(len(indices) - 1)
            ):
                return title_group, issues
        issues.append(
            f"instrument_panel: 标题 {title_group.value} 与右侧仪器行顺序/映射不一致"
            "（不能确认当前选中组）"
        )
        return None, issues

    if row_ids:
        if len(candidates) == 1:
            return candidates[0], issues
        if len(candidates) > 1:
            issues.append(
                "instrument_panel: 顶部标题未读到，右侧仪器行可匹配多个仪器组，"
                "不能确认当前组"
            )
            return None, issues
        if group_text:
            issues.append(
                f"instrument_panel: 顶部选中项 {group_text!r} 不在 InstrumentGroup"
                " 枚举中，且右侧行不能确认目标组/可用仪器"
            )
        else:
            issues.append(
                "instrument_panel: 未读到顶部选中项，且右侧仪器行不能确认当前组"
            )
        return None, issues

    if group_text:
        issues.append(
            f"instrument_panel: 顶部选中项 {group_text!r} 不在 InstrumentGroup 枚举中，"
            "不能确认仪器组/可用仪器"
        )
    else:
        issues.append("instrument_panel: 未读到顶部选中项，不能确认仪器组/可用仪器")
    return None, issues


def _build_instrument_panel(
    image: Image.Image,
    tokens: Sequence[OcrToken],
    *,
    title_group: InstrumentGroup | None,
    group_text: str,
) -> InstrumentPanelObservation:
    """由仪器组弹层的图 + 全图 token 构建清单观测（不依赖 rec-only）。

    - 行 = 右侧清单区内以「仪器」结尾的 token（排除「内含下列仪器」标题）；
    - 组必须由标题 + 右侧行共同确认（滚动列表时顶部可见项不等于选中组）；
    - 「已使用」同时核验 OCR 同行归属 **与逐行徽标像素**：像素无法判定、
      OCR 与像素矛盾、归属不明都记 issue 且 complete=False，不报告可用仪器；
    - 只有组已确认、行数/映射/顺序都与 ``group.instruments`` 一致、所有行
      使用状态均确认时才 complete；不完整时 available 恒为空。
    """
    issues: list[str] = []
    row_tokens: list[OcrToken] = []
    used_tags: list[OcrToken] = []
    for token in ordered_tokens(tokens):
        if not token_in_region(token, INSTRUMENT_PANEL_REGION):
            continue
        text: str = compact_text(token.text)
        if _INSTRUMENT_PANEL_USED_MARKER in text:
            used_tags.append(token)
        elif text.endswith("仪器") and text != _INSTRUMENT_PANEL_HEADER:
            row_tokens.append(token)
    row_tokens.sort(key=lambda row_token: (row_token.center_y, row_token.x0))
    row_ids: list[InstrumentId | None] = [
        instrument_id_from_ui_text(row_token.text.strip())
        for row_token in row_tokens
    ]
    group: InstrumentGroup | None
    group, group_issues = _resolve_instrument_group(title_group, row_ids, group_text)
    issues.extend(group_issues)

    ocr_used: list[bool] = [False for _ in row_tokens]
    attribution_ok: bool = True
    for tag in used_tags:
        matched_indices: list[int] = []
        for index, row_token in enumerate(row_tokens):
            if _tag_belongs_to_row(tag, row_token):
                matched_indices.append(index)
        if len(matched_indices) == 1:
            ocr_used[matched_indices[0]] = True
            continue
        attribution_ok = False
        if not matched_indices:
            issues.append(
                f"instrument_panel: 「已使用」标记 ({tag.x0},{tag.y0},{tag.x1},{tag.y1}) "
                "无法归属到任何仪器行（不猜）"
            )
        else:
            for index in matched_indices:
                ocr_used[index] = True
            issues.append("instrument_panel: 「已使用」标记同时命中多行，无法确定归属（不猜）")

    badges: tuple[_BadgeRead, ...] = _read_instrument_badge_pixels(image, row_tokens)
    used_flags: list[bool] = []
    for index, row_token in enumerate(row_tokens):
        ocr_flag: bool = ocr_used[index]
        badge: _BadgeRead = badges[index]
        row_label: str = row_token.text.strip()
        if not badge.known:
            issues.append(
                f"instrument_panel: 第 {index + 1} 行 {row_label!r} 的「已使用」徽标"
                "无法由像素/OCR 确认，不报告可用仪器"
            )
            used_flags.append(ocr_flag)
        elif ocr_flag and not badge.used:
            issues.append(
                f"instrument_panel: 第 {index + 1} 行 {row_label!r} OCR 有“已使用”"
                "但像素为未使用，证据矛盾（不猜）"
            )
            used_flags.append(True)
        else:
            # 像素明确为已使用（即使 OCR 漏读徽标文字）也按已使用处理。
            used_flags.append(ocr_flag or badge.used)

    rows: list[InstrumentPanelRow] = []
    for index, row_token in enumerate(row_tokens):
        row_text: str = row_token.text.strip()
        row_id: InstrumentId | None = row_ids[index]
        if row_id is None:
            issues.append(
                f"instrument_panel: 第 {index + 1} 行 {row_text!r} 无法映射到 InstrumentId"
            )
        rows.append(
            InstrumentPanelRow(
                instrument_id=row_id,
                text=row_text,
                used=used_flags[index],
            )
        )

    rows_complete: bool = False
    if group is not None:
        expected: tuple[InstrumentId, ...] = group.instruments
        if len(rows) != len(expected):
            issues.append(
                f"instrument_panel: 仅读到 {len(rows)}/{len(expected)} 行"
                "（弹层未完整显示或 OCR 漏行），不报告可用仪器"
            )
        else:
            order_ok: bool = True
            for index, row in enumerate(rows):
                if row.instrument_id is None:
                    order_ok = False
                elif row.instrument_id is not expected[index]:
                    issues.append(
                        f"instrument_panel: 第 {index + 1} 行 {row.instrument_id.value!r} "
                        f"与 {group.value} 的仪器顺序不符（期望 {expected[index].value!r}）"
                    )
                    order_ok = False
            rows_complete = order_ok

    complete: bool = group is not None and rows_complete and attribution_ok and not issues
    available: list[InstrumentId] = []
    if complete:
        for row in rows:
            if row.used:
                continue
            if row.instrument_id is not None:
                available.append(row.instrument_id)
    can_refill: bool = _INSTRUMENT_PANEL_REFILL_TEXT in tokens_compact(tokens)
    return InstrumentPanelObservation(
        group=group,
        rows=tuple(rows),
        available_instrument_ids=tuple(available),
        complete=complete,
        can_refill=can_refill,
        issues=tuple(issues),
        group_text=group_text,
    )


def read_instrument_panel_hud(
    image: Image.Image,
    tokens: Sequence[OcrToken],
    ocr: OcrReader,
) -> InstrumentPanelObservation:
    """读取拍卖主页「仪器组合」弹层的仪器清单与可用仪器（P4）。

    仅当页面为 AUCTION_HOME 且 ``classify_home_overlay`` 为 INSTRUMENT_GROUP 时
    解析；否则返回 fail-closed 结果（group=None、rows=()、complete=False、
    available 为空）。完整可见且顺序与 ``InstrumentGroup.instruments`` 一致时
    ``available_instrument_ids`` 才给出未使用仪器；被底部遮挡/OCR 漏行时只给
    ``complete=False`` 与 issues，绝不猜隐藏行。
    """
    token_tuple: tuple[OcrToken, ...] = tuple(tokens)
    ctx: _ReadContext = _ReadContext(image=image, tokens=token_tuple, ocr=ocr)
    page: PageMatch = classify_page(token_tuple)
    overlay: HomeOverlay = classify_home_overlay(token_tuple)
    if page.page is not PageKind.AUCTION_HOME or overlay is not HomeOverlay.INSTRUMENT_GROUP:
        return InstrumentPanelObservation(
            group=None,
            rows=(),
            available_instrument_ids=(),
            complete=False,
            can_refill=False,
            issues=(
                "instrument_panel: 当前不在拍卖主页仪器组弹层"
                f"（page={page.page.value}, overlay={overlay.value}）",
            ),
            group_text="",
        )
    title_group: InstrumentGroup | None
    top_text: str
    title_group, top_text = _read_setup_instrument_group(ctx, token_tuple)
    return _build_instrument_panel(
        image, token_tuple, title_group=title_group, group_text=top_text
    )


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
    instrument_group_absent_confirmed: bool = False
    instrument_panel: InstrumentPanelObservation | None = None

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
            if _has_instrument_placeholder(token_tuple):
                # 主页显示「请选择仪器组合」是正常的“未装备”状态，不是未读到。
                instrument_group_absent_confirmed = True
            else:
                issues.append("instrument_group: 未读到")
    elif overlay is HomeOverlay.INSTRUMENT_GROUP:
        title_group: InstrumentGroup | None
        top_text: str
        title_group, top_text = _read_setup_instrument_group(ctx, token_tuple)
        instrument_panel: InstrumentPanelObservation | None = _build_instrument_panel(
            image, token_tuple, title_group=title_group, group_text=top_text
        )
        # 顶部可见文字在列表滚动后可能不是选中组；以“标题+右侧行”共同确认的
        # panel.group 为准，并把面板的阻断问题并入 setup/read 的 issues，避免
        # 错误组以“干净读取”的外观外泄。
        instrument_group = instrument_panel.group
        issues.extend(instrument_panel.issues)

    return SetupHudObservation(
        overlay=overlay,
        venue=venue,
        assistant=assistant,
        instrument_group=instrument_group,
        assets=assets.value if assets.ok else 0,
        issues=tuple(issues),
        instrument_group_absent_confirmed=instrument_group_absent_confirmed,
        instrument_panel=instrument_panel,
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


def _bid_amount_from_tokens(tokens: Sequence[OcrToken]) -> _BidAmountRead | None:
    """从出价输入层的全图 token 判定金额/空输入。

    返回 None 表示输入框区域完全没有任何金额/空位证据（交给 rec-only 兜底）。
    一旦看到数字 token 就做整段严格判定：精确整数只接受 ``123456`` / ``123,456``
    这类格式；K/M 缩写只作为辅助显示，不能单独当精确金额；畸形格式、多个精确
    候选、金额与「可输入范围」同时出现都 fail-closed。
    """
    exact_literals: list[str] = []
    abbrev_literals: list[str] = []
    malformed_literals: list[str] = []
    has_range_hint: bool = False
    for token in ordered_tokens(tokens):
        if not token_in_region(token, BID_AMOUNT_REGION):
            continue
        text: str = compact_text(token.text)
        if _BID_AMOUNT_RANGE_MARKER in text:
            if _BID_EMPTY_HINT_RE.fullmatch(text) is not None:
                has_range_hint = True
            else:
                # “可输入范围…”里夹带额外金额/畸形内容时不能当作空输入。
                malformed_literals.append(text)
            continue
        has_digit: bool = False
        for char in text:
            if char.isdigit():
                has_digit = True
                break
        if not has_digit:
            continue
        if _EXACT_INT_AMOUNT_RE.fullmatch(text) is not None:
            exact_literals.append(text)
        elif _ABBREVIATED_AMOUNT_RE.fullmatch(text) is not None:
            abbrev_literals.append(text)
        else:
            malformed_literals.append(text)
    if not exact_literals and not abbrev_literals and not malformed_literals and not has_range_hint:
        return None
    if len(exact_literals) > 1:
        return _BidAmountRead(
            read_ok=False,
            issue=f"bid_amount: 输入框出现多个精确金额候选 {exact_literals!r}，拒绝猜测",
        )
    if len(exact_literals) == 1:
        if has_range_hint:
            return _BidAmountRead(
                read_ok=False,
                issue="bid_amount: 同时出现已输入金额与「可输入范围」空位提示，证据矛盾",
            )
        if malformed_literals:
            return _BidAmountRead(
                read_ok=False,
                issue=(
                    f"bid_amount: 输入框同时出现畸形金额候选 {malformed_literals!r}，"
                    "拒绝猜测"
                ),
            )
        literal: str = exact_literals[0]
        return _BidAmountRead(
            read_ok=True,
            amount=int(literal.replace(",", "")),
            empty=False,
        )
    if malformed_literals:
        return _BidAmountRead(
            read_ok=False,
            issue=f"bid_amount: 输入框金额格式不合法：{malformed_literals[0]!r}",
        )
    if abbrev_literals:
        if has_range_hint:
            return _BidAmountRead(
                read_ok=False,
                issue="bid_amount: 仅识别到 K/M 缩写且同时出现「可输入范围」提示，证据矛盾",
            )
        return _BidAmountRead(
            read_ok=False,
            issue=(
                f"bid_amount: 仅识别到 K/M 缩写 {abbrev_literals[0]!r}，"
                "不能当精确金额"
            ),
        )
    # 只剩「可输入范围」空位提示：清空是合法空输入，不是没读到。
    return _BidAmountRead(read_ok=True, amount=0, empty=True)


def _bid_amount_from_rec(rec_text: str) -> _BidAmountRead:
    """rec-only 兜底：整段文本必须是精确整数、K/M 缩写或「可输入范围」空位提示。"""
    text: str = compact_text(rec_text)
    if not text:
        return _BidAmountRead(
            read_ok=False,
            issue="bid_amount: 输入框区域未读到已输入金额或「可输入范围」空位提示",
        )
    if _BID_AMOUNT_RANGE_MARKER in text:
        if _BID_EMPTY_HINT_RE.fullmatch(text) is not None:
            return _BidAmountRead(read_ok=True, amount=0, empty=True)
        return _BidAmountRead(
            read_ok=False,
            issue=(
                "bid_amount: 「可输入范围」空位提示夹带额外金额/畸形内容，"
                f"拒绝判为空输入：{text!r}"
            ),
        )
    if _EXACT_INT_AMOUNT_RE.fullmatch(text) is not None:
        return _BidAmountRead(read_ok=True, amount=int(text.replace(",", "")), empty=False)
    if _ABBREVIATED_AMOUNT_RE.fullmatch(text) is not None:
        return _BidAmountRead(
            read_ok=False,
            issue=f"bid_amount: 仅识别到 K/M 缩写 {text!r}，不能当精确金额",
        )
    return _BidAmountRead(
        read_ok=False,
        issue=f"bid_amount: 输入框区域读数不是合法精确整数：{text!r}",
    )


def read_bid_amount_hud(
    image: Image.Image,
    tokens: Sequence[OcrToken],
    ocr: OcrReader,
) -> BidAmountHudObservation:
    """回读回合页出价输入层的精确整数金额 / 合法空输入（P4）。

    - 仅当 ``classify_page`` 为 AUCTION_ROUND 且 ``classify_round_overlay`` 为
      BID_ENTRY 时才可能 ``read_ok=True``；否则 fail-closed（amount=0、
      empty=False、issues 说明原因）。
    - 全图 token 优先：只在输入框区域（``BID_AMOUNT_REGION``）内按整段严格格式
      解析；推荐出价、可输入范围数值、K/M 缩写都不得当精确金额。区域完全没有
      数字/空位证据时才用 rec-only 兜底。
    - 空输入（看到「可输入范围0~…」）= ``read_ok=True, empty=True, amount=0``，
      与“没读到”（read_ok=False）严格区分。
    """
    token_tuple: tuple[OcrToken, ...] = tuple(tokens)
    page: PageMatch = classify_page(token_tuple)
    if page.page is not PageKind.AUCTION_ROUND:
        return BidAmountHudObservation(
            page=page.page,
            round_no=0,
            amount=0,
            read_ok=False,
            empty=False,
            issues=(f"bid_amount: 当前页面 {page.page.value} 不是拍卖回合页",),
        )
    overlay: RoundOverlay = classify_round_overlay(token_tuple)
    if overlay is not RoundOverlay.BID_ENTRY:
        return BidAmountHudObservation(
            page=page.page,
            round_no=page.round_no,
            amount=0,
            read_ok=False,
            empty=False,
            issues=(f"bid_amount: 当前不在出价输入层（overlay={overlay.value}）",),
        )
    tokens_read: _BidAmountRead | None = _bid_amount_from_tokens(token_tuple)
    evidence: _BidAmountRead
    if tokens_read is not None:
        evidence = tokens_read
    else:
        ctx: _ReadContext = _ReadContext(image=image, tokens=token_tuple, ocr=ocr)
        evidence = _bid_amount_from_rec(ctx.rec(BID_AMOUNT_REC_REGION))
    read_issues: tuple[str, ...] = (evidence.issue,) if evidence.issue else ()
    return BidAmountHudObservation(
        page=page.page,
        round_no=page.round_no,
        amount=evidence.amount,
        read_ok=evidence.read_ok,
        empty=evidence.empty,
        issues=read_issues,
    )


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

    def read_region(self, image: Image.Image, region: OcrRegion) -> str:
        """P7 快速探针：对单区域做 rec-only OCR（不做全图检测；返回规范化文本）。"""
        if not isinstance(image, Image.Image):
            raise TypeError("read_region 需要 PIL.Image.Image")
        if not isinstance(region, OcrRegion):
            raise TypeError("read_region 需要 OcrRegion")
        if image.size != (DESIGN_WIDTH, DESIGN_HEIGHT):
            raise ValueError(
                f"read_region 只接受 1920×1080 客户区图，实际 "
                f"{image.size[0]}×{image.size[1]}"
            )
        return self._ocr.read_region(image, region)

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
            bid_amount_hud: BidAmountHudObservation | None = None
            if page.page is PageKind.AUCTION_ROUND:
                round_hud: RoundHudObservation | None = read_round_hud(
                    image, tokens, self._ocr, page=page
                )
                issues.extend(round_hud.issues)
                if round_hud.overlay is RoundOverlay.BID_ENTRY:
                    bid_amount_hud = read_bid_amount_hud(image, tokens, self._ocr)
                    issues.extend(bid_amount_hud.issues)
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
                bid_amount_hud=bid_amount_hud,
            )
