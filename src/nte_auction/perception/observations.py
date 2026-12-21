"""回合页的结构化观测，以及中央情报窗口 → ``InfoObservation`` 的解析。

本模块只定义不可变数据与纯文本解析，不读图、不调用 OCR 引擎。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum

from nte_auction.domain.enums import BoxType, InstrumentGroup, InstrumentId, PageKind, Venue
from nte_auction.models.bidding import AssistantRole, Player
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
from nte_auction.perception.ocr import OcrRegion, OcrToken
from nte_auction.perception.page import HomeOverlay, RoundOverlay
from nte_auction.perception.textutil import compact_text, token_in_region

__all__: list[str] = [
    "HomeOverlay",
    "RoundOverlay",
    "INSTRUMENT_UI_LABELS",
    "instrument_id_from_ui_text",
    "round_instrument_cards",
    "InstrumentPanelRow",
    "InstrumentPanelObservation",
    "BidAmountHudObservation",
    "RoundDisplayMode",
    "RevealedBidKind",
    "RevealedBid",
    "RoundHudObservation",
    "InfoParseResult",
    "INFO_WINDOW_REGION",
    "parse_info_statement",
    "parse_info_window",
    "parse_info_observations",
    "merge_info_observations",
]

# 中央情报窗口（1080p）：token 中心点落在其中才参与情报解析。
INFO_WINDOW_REGION: OcrRegion = OcrRegion(740, 240, 1300, 900)

_QUALITY_BY_CHAR: dict[str, Quality] = {
    "白": Quality.WHITE,
    "绿": Quality.GREEN,
    "蓝": Quality.BLUE,
    "紫": Quality.PURPLE,
    "金": Quality.GOLD,
    "红": Quality.RED,
}
_QUALITY_COLOR_RE: re.Pattern[str] = re.compile(r"[白绿蓝紫金红]色")
_INFO_VALUE_KEYWORDS: tuple[str, ...] = ("总件数", "总数量", "平均价值", "总额", "所占格数")
_AMOUNT_LITERAL_RE: re.Pattern[str] = re.compile(r"^(?:\d{1,3}(?:,\d{3})+|\d+)$")
_CHINESE_CELL_COUNTS: dict[str, int] = {
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}
_CELL_COUNT_RE: re.Pattern[str] = re.compile(
    r"(?:(\d{1,2})|([一二两三四五六七八九十]))格藏品"
)
_INFO_HEADER_MIN_HEIGHT: int = 30
_KNOWN_HEADER_TEXTS: frozenset[str] = frozenset(
    {item.value for item in InstrumentId}
    | {role.value for role in AssistantRole if role is not AssistantRole.UNKNOWN}
    | {"拍卖师公开情报"}
)

# 仪器清单界面文案 → InstrumentId 的显式映射。
# 2026-12-20 官方清单更新后，枚举值就是完整 UI 文案，不再有旧简称差异；
# 只做整段显式匹配，不做包含/模糊猜测。
INSTRUMENT_UI_LABELS: dict[str, InstrumentId] = {
    instrument.value: instrument for instrument in InstrumentId
}

_INSTRUMENT_UI_ALIASES: dict[str, InstrumentId] = {
    # 实机列表/使用后日志为中文“二格均价仪器”；兼容 OCR 把“二”认成阿拉伯数字。
    "2格均价仪器": InstrumentId.TWO_CELL_AVERAGE,
}


def instrument_id_from_ui_text(text: str) -> InstrumentId | None:
    """把仪器清单里的一行 UI 文案映射为 ``InstrumentId``。

    仅接受 ``INSTRUMENT_UI_LABELS`` 里的整段文案（先去空白/NFKC）；
    不在 20 种官方仪器内的任何旧文案返回 None，绝不模糊猜。
    """
    compact: str = compact_text(text)
    canonical: InstrumentId | None = INSTRUMENT_UI_LABELS.get(compact)
    if canonical is not None:
        return canonical
    return _INSTRUMENT_UI_ALIASES.get(compact)


def round_instrument_cards(tokens: Sequence[OcrToken]) -> tuple[InstrumentId, ...]:
    """回合页中央情报区里已使用的仪器卡标题（按出现顺序去重，P7 实机核对用）。

    卡片会累积显示本局此前回合用过的仪器；只用于验证“本回合登记的仪器确实
    出现在屏幕上”和发现选错行，不推测其它玩家/回合归属。
    """
    found: list[InstrumentId] = []
    for token in tokens:
        if not token_in_region(token, INFO_WINDOW_REGION):
            continue
        instrument: InstrumentId | None = instrument_id_from_ui_text(token.text)
        if instrument is not None and instrument not in found:
            found.append(instrument)
    return tuple(found)


class RoundDisplayMode(Enum):
    """回合页左侧玩家列表的显示模式。"""

    NORMAL = "normal"
    BID_REVEAL_PARTIAL = "bid_reveal_partial"
    BID_REVEAL_COMPLETE = "bid_reveal_complete"


class RevealedBidKind(Enum):
    """公示值类型：金额（可能为 0 = 出价 0/已退出）或名次（1..4）。"""

    AMOUNT = "amount"
    RANK = "rank"


@dataclass(frozen=True, slots=True)
class RevealedBid:
    """公示动画中一名玩家已经揭示的当前回合出价/名次。

    没有揭示的玩家在 ``RoundHudObservation.revealed_bids`` 中为 ``None``；
    对象存在即代表有效值。``kind`` 区分金额与名次，因此 ``amount == 0``
    是合法的“出价为 0/已退出”，不会被当成缺失。
    """

    player_index: int
    kind: RevealedBidKind
    text: str
    amount: int = 0
    rank: int = 0

    def __post_init__(self) -> None:
        if (
            not isinstance(self.player_index, int)
            or isinstance(self.player_index, bool)
            or not 0 <= self.player_index <= 3
        ):
            raise ValueError(f"RevealedBid.player_index 必须是 0..3：{self.player_index!r}")
        if not isinstance(self.kind, RevealedBidKind):
            raise ValueError(f"RevealedBid.kind 非法：{self.kind!r}")
        if not isinstance(self.text, str) or not self.text:
            raise ValueError("RevealedBid.text 必须是非空字符串")
        if not isinstance(self.amount, int) or isinstance(self.amount, bool) or self.amount < 0:
            raise ValueError(f"RevealedBid.amount 必须是非负 int：{self.amount!r}")
        if not isinstance(self.rank, int) or isinstance(self.rank, bool) or self.rank < 0:
            raise ValueError(f"RevealedBid.rank 必须是非负 int：{self.rank!r}")
        if self.kind is RevealedBidKind.AMOUNT:
            if self.rank != 0:
                raise ValueError("金额型 RevealedBid 的 rank 必须为 0")
        else:
            if self.amount != 0:
                raise ValueError("名次型 RevealedBid 的 amount 必须为 0")
            if not 1 <= self.rank <= 4:
                raise ValueError(f"名次型 RevealedBid 的 rank 必须在 1..4：{self.rank}")

    @property
    def value(self) -> int:
        """按 kind 取有效数值（金额或名次）。"""
        if self.kind is RevealedBidKind.AMOUNT:
            return self.amount
        return self.rank

    @property
    def is_rank(self) -> bool:
        return self.kind is RevealedBidKind.RANK


def _ensure_int(name: str, value: int, minimum: int = 0) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise ValueError(f"{name} 必须是 >= {minimum} 的 int：{value!r}")


@dataclass(frozen=True, slots=True)
class InstrumentPanelRow:
    """仪器组弹层里的一行仪器。

    ``instrument_id=None`` 表示该行 UI 文案不在 ``INSTRUMENT_UI_LABELS`` 里
    （例如旧版未纳入支持的仪器组），仍保留原文但不冒充某个已知仪器。
    """

    instrument_id: InstrumentId | None
    text: str
    used: bool

    def __post_init__(self) -> None:
        if self.instrument_id is not None and not isinstance(self.instrument_id, InstrumentId):
            raise ValueError(f"非法 instrument_id：{self.instrument_id!r}")
        if not isinstance(self.text, str):
            raise ValueError(f"InstrumentPanelRow.text 必须是 str：{self.text!r}")
        if not isinstance(self.used, bool):
            raise ValueError("InstrumentPanelRow.used 必须是 bool")


@dataclass(frozen=True, slots=True)
class InstrumentPanelObservation:
    """拍卖主页「仪器组合」弹层（仪器清单）的结构化观测。

    - ``group``：由标题与右侧仪器行共同确认的当前选中组；滚动后顶部可见行
      不等于选中组；不在枚举/无法确认（如旧组、滚动失配）时为 None；
    - ``rows``：右侧清单按纵坐标顺序；每行带映射后的 InstrumentId（或 None）、
      原文与同行「已使用」判定；
    - ``complete``：仅当组已确认、可见行数与 ``group.instruments`` 完全一致、
      每行文案可映射且顺序一致、每行「已使用」状态均由 OCR 与徽标像素互证且
      无归属不明/矛盾时为 True；
    - ``available_instrument_ids``：**仅当 complete=True 且无阻断 issue 时**给出
      按组顺序排列的未使用仪器；不完整/未知组时恒为空 tuple（不猜隐藏行）；
      完整面板全部已使用时 complete=True 且为空 tuple；
    - ``can_refill``：画面底部是否存在「一键补全」按钮；
    - ``issues``：分组/行缺失/顺序/「已使用」归属等阻断原因。
    """

    group: InstrumentGroup | None
    rows: tuple[InstrumentPanelRow, ...]
    available_instrument_ids: tuple[InstrumentId, ...]
    complete: bool
    can_refill: bool
    issues: tuple[str, ...] = ()
    group_text: str = ""

    def __post_init__(self) -> None:
        if self.group is not None and not isinstance(self.group, InstrumentGroup):
            raise ValueError(f"非法 group：{self.group!r}")
        if not isinstance(self.rows, tuple):
            raise ValueError("InstrumentPanelObservation.rows 必须是 tuple")
        for row in self.rows:
            if not isinstance(row, InstrumentPanelRow):
                raise ValueError(f"rows 元素必须是 InstrumentPanelRow：{row!r}")
        if not isinstance(self.available_instrument_ids, tuple):
            raise ValueError("InstrumentPanelObservation.available_instrument_ids 必须是 tuple")
        for instrument_id in self.available_instrument_ids:
            if not isinstance(instrument_id, InstrumentId):
                raise ValueError(
                    "available_instrument_ids 元素必须是 InstrumentId："
                    f"{instrument_id!r}"
                )
        if not isinstance(self.complete, bool):
            raise ValueError("InstrumentPanelObservation.complete 必须是 bool")
        if not isinstance(self.can_refill, bool):
            raise ValueError("InstrumentPanelObservation.can_refill 必须是 bool")
        if not isinstance(self.issues, tuple):
            raise ValueError("InstrumentPanelObservation.issues 必须是 tuple")
        for issue in self.issues:
            if not isinstance(issue, str):
                raise ValueError(f"issues 元素必须是 str：{issue!r}")
        if not isinstance(self.group_text, str):
            raise ValueError("InstrumentPanelObservation.group_text 必须是 str")
        if not self.complete and self.available_instrument_ids:
            raise ValueError("不完整的仪器清单不得报告 available_instrument_ids")
        if self.complete and self.group is None:
            raise ValueError("complete=True 时必须确认 group")
        if self.group is not None:
            for instrument_id in self.available_instrument_ids:
                if instrument_id not in self.group.instruments:
                    raise ValueError(
                        f"available_instrument_ids 含不属于 {self.group.value} 的仪器："
                        f"{instrument_id.value}"
                    )


@dataclass(frozen=True, slots=True)
class BidAmountHudObservation:
    """回合页出价输入层的精确金额回读（P4）。

    - ``read_ok=True, empty=False``：``amount`` 是输入框内整段严格格式的精确整数
      （``0`` 也是合法的已输入金额）；
    - ``read_ok=True, empty=True``：输入框为空（看到「可输入范围」空位提示），
      ``amount=0``；清空是合法状态，不是“没读到”，自动化可据此清空重输；
    - ``read_ok=False``：非回合页、非 ``BID_ENTRY``、金额畸形、多候选/矛盾证据或
      完全没读到；此时 ``amount=0``、``empty=False``，绝不拿推荐价、K/M 缩写或
      可输入范围当精确金额。
    """

    page: PageKind
    round_no: int
    amount: int
    read_ok: bool
    empty: bool
    issues: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.page, PageKind):
            raise ValueError(f"BidAmountHudObservation.page 必须是 PageKind：{self.page!r}")
        if (
            not isinstance(self.round_no, int)
            or isinstance(self.round_no, bool)
            or self.round_no < 0
        ):
            raise ValueError(
                f"BidAmountHudObservation.round_no 必须是非负 int：{self.round_no!r}"
            )
        if self.page is PageKind.AUCTION_ROUND:
            if not 1 <= self.round_no <= 6:
                raise ValueError(
                    f"回合页的 round_no 必须在 1..6：{self.round_no}"
                )
        elif self.round_no != 0:
            raise ValueError(f"非回合页的 round_no 必须为 0：{self.round_no}")
        if not isinstance(self.amount, int) or isinstance(self.amount, bool) or self.amount < 0:
            raise ValueError(
                f"BidAmountHudObservation.amount 必须是非负 int：{self.amount!r}"
            )
        if not isinstance(self.read_ok, bool):
            raise ValueError("BidAmountHudObservation.read_ok 必须是 bool")
        if not isinstance(self.empty, bool):
            raise ValueError("BidAmountHudObservation.empty 必须是 bool")
        if not isinstance(self.issues, tuple):
            raise ValueError("BidAmountHudObservation.issues 必须是 tuple")
        for issue in self.issues:
            if not isinstance(issue, str):
                raise ValueError(f"issues 元素必须是 str：{issue!r}")
        if self.empty and not self.read_ok:
            raise ValueError("empty=True 只能表示 read_ok=True 的合法空输入")
        if self.empty and self.amount != 0:
            raise ValueError(f"空输入的 amount 必须为 0：{self.amount}")
        if not self.read_ok and self.amount != 0:
            raise ValueError(f"read_ok=False 时 amount 必须为 0：{self.amount}")


@dataclass(frozen=True, slots=True)
class RoundHudObservation:
    """一个回合页（含出价输入层/公示动画）的结构化观测。

    - ``history_complete=True`` 表示左侧正常槽位布局可用：已完成回合的
      ``Player.bidding_history`` 已读出；当前/未来回合保持 0。
    - 出价/名次公示动画布局没有历史槽：``history_complete=False``，历史全部
      保持 0（不伪造），当前回合已揭示的值放 ``revealed_bids``。
    - ``revealed_bids`` 元素 ``None`` 表示该玩家尚未揭示（partial）。
    """

    round_no: int
    buff: FieldBuff | None
    box: BoxType | None
    venue: Venue | None
    assistant: AssistantRole
    system_estimate: int
    assets: int
    countdown_seconds: int
    players: tuple[Player, ...]
    infos: tuple[InfoObservation, ...]
    display_mode: RoundDisplayMode
    history_complete: bool
    revealed_bids: tuple[RevealedBid | None, ...]
    overlay: RoundOverlay = RoundOverlay.NONE
    issues: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (
            not isinstance(self.round_no, int)
            or isinstance(self.round_no, bool)
            or not 1 <= self.round_no <= 6
        ):
            raise ValueError(f"RoundHudObservation.round_no 必须在 1..6：{self.round_no!r}")
        if self.buff is not None and not isinstance(self.buff, FieldBuff):
            raise ValueError(f"非法 buff：{self.buff!r}")
        if self.box is not None and not isinstance(self.box, BoxType):
            raise ValueError(f"非法 box：{self.box!r}")
        if self.venue is not None and not isinstance(self.venue, Venue):
            raise ValueError(f"非法 venue：{self.venue!r}")
        if not isinstance(self.assistant, AssistantRole):
            raise ValueError(f"非法 assistant：{self.assistant!r}")
        _ensure_int("RoundHudObservation.system_estimate", self.system_estimate)
        _ensure_int("RoundHudObservation.assets", self.assets)
        _ensure_int("RoundHudObservation.countdown_seconds", self.countdown_seconds)
        if not isinstance(self.players, tuple) or len(self.players) != 4:
            raise ValueError("RoundHudObservation.players 必须是长度 4 的 tuple")
        for player in self.players:
            if not isinstance(player, Player):
                raise ValueError(f"players 元素必须是 Player：{player!r}")
        if not isinstance(self.infos, tuple):
            raise ValueError("RoundHudObservation.infos 必须是 tuple")
        for info in self.infos:
            if not isinstance(info, InfoObservation):
                raise ValueError(f"infos 元素必须是 InfoObservation：{info!r}")
        if not isinstance(self.display_mode, RoundDisplayMode):
            raise ValueError(f"非法 display_mode：{self.display_mode!r}")
        if not isinstance(self.history_complete, bool):
            raise ValueError("RoundHudObservation.history_complete 必须是 bool")
        if self.display_mode is not RoundDisplayMode.NORMAL and self.history_complete:
            raise ValueError("公示动画布局没有历史槽，history_complete 必须为 False")
        if not isinstance(self.revealed_bids, tuple) or len(self.revealed_bids) != 4:
            raise ValueError("RoundHudObservation.revealed_bids 必须是长度 4 的 tuple")
        for bid in self.revealed_bids:
            if bid is not None and not isinstance(bid, RevealedBid):
                raise ValueError(f"revealed_bids 元素必须是 RevealedBid 或 None：{bid!r}")
        if not isinstance(self.overlay, RoundOverlay):
            raise ValueError(f"非法 overlay：{self.overlay!r}")
        if not isinstance(self.issues, tuple):
            raise ValueError("RoundHudObservation.issues 必须是 tuple")
        for issue in self.issues:
            if not isinstance(issue, str):
                raise ValueError(f"issues 元素必须是 str：{issue!r}")


@dataclass(frozen=True, slots=True)
class InfoParseResult:
    """情报窗口解析结果（含无法解析/归属不明的 issues）。"""

    observations: tuple[InfoObservation, ...]
    issues: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _InfoLine:
    """把同排 token 合并后的一行文字（仅模块内部使用）。"""

    text: str
    y0: int
    y1: int
    is_header: bool

    @property
    def height(self) -> int:
        return self.y1 - self.y0


def _is_info_header(text: str, height: int) -> bool:
    """卡片标题的判定：已知标题文本，或标题字号明显大于正文。"""
    if text in _KNOWN_HEADER_TEXTS:
        return True
    if "拍卖师公开情报" in text:
        return True
    return height >= _INFO_HEADER_MIN_HEIGHT


def _group_info_lines(tokens: Sequence[OcrToken]) -> list[_InfoLine]:
    """筛选情报窗口内 token，按纵坐标聚类成行并按阅读顺序返回。"""
    inside: list[OcrToken] = [token for token in tokens if token_in_region(token, INFO_WINDOW_REGION)]
    if not inside:
        # 便于纯函数测试：传入的 token 若都不在窗口内，则按原样使用。
        inside: list[OcrToken] = list(tokens)
    ordered: list[OcrToken] = sorted(inside, key=lambda token: (token.y0, token.x0))
    raw_groups: list[list[OcrToken]] = []
    for token in ordered:
        attached: bool = False
        for group in raw_groups:
            group_y0: int = min(member.y0 for member in group)
            group_y1: int = max(member.y1 for member in group)
            overlap: int = min(group_y1, token.y1) - max(group_y0, token.y0)
            min_height: int = max(1, min(group_y1 - group_y0, token.y1 - token.y0))
            if overlap >= 0.5 * min_height:
                group.append(token)
                attached: bool = True
                break
        if not attached:
            raw_groups.append([token])
    lines: list[_InfoLine] = []
    for group in raw_groups:
        group.sort(key=lambda token: token.x0)
        text: str = compact_text("".join(token.text for token in group))
        y0: int = min(token.y0 for token in group)
        y1: int = max(token.y1 for token in group)
        lines.append(
            _InfoLine(
                text=text,
                y0=y0,
                y1=y1,
                is_header=_is_info_header(text, y1 - y0),
            )
        )
    lines.sort(key=lambda line: (line.y0, line.y1))
    return lines


def _extract_qualities(body: str) -> tuple[Quality, ...]:
    """从「…品质藏品」前的片段提取品质（保持出现顺序、去重）。"""
    anchor: int = body.find("藏品")
    prefix: str = body[:anchor] if anchor >= 0 else body
    found: list[Quality] = []
    for color in _QUALITY_COLOR_RE.findall(prefix):
        quality: Quality = _QUALITY_BY_CHAR[color[0]]
        if quality not in found:
            found.append(quality)
    if found:
        return tuple(found)
    # OCR 偶尔漏掉“色”字：退化为单字匹配（只在“藏品”前的片段里找）。
    for char in prefix:
        quality_or_none: Quality | None = _QUALITY_BY_CHAR.get(char)
        if quality_or_none is not None and quality_or_none not in found:
            found.append(quality_or_none)
    return tuple(found)


def _parse_unsigned_literal(literal: str) -> int:
    if not _AMOUNT_LITERAL_RE.fullmatch(literal):
        raise ValueError(f"非法数值字面量：{literal!r}")
    return int(literal.replace(",", ""))


def _extract_statement_value(body: str) -> int:
    """取「为X」后的数值；OCR 漏“为”时退化为取关键词后的最后一个数字。"""
    match: re.Match[str] | None = re.search(r"为[:：]?(\d[\d,]*)", body)
    literal: str = ""
    if match is not None:
        literal: str = match.group(1)
    else:
        positions: list[int] = [
            body.rfind(keyword) for keyword in _INFO_VALUE_KEYWORDS if keyword in body
        ]
        if positions:
            tail: str = body[max(positions):]
            numbers: list[str] = re.findall(r"\d[\d,]*", tail)
            if numbers:
                literal: str = numbers[-1]
    if not literal:
        raise ValueError(f"情报句缺少数值：{body}")
    return _parse_unsigned_literal(literal)


def parse_info_statement(text: str, *, is_public: bool) -> InfoObservation | None:
    """把一条「本局内…」情报文本解析为对应的 InfoObservation 子类。

    不含「本局内」的文本返回 None（不是情报句）；是情报句但无法识别时抛
    ValueError，由调用方记录 issue。
    """
    compact: str = compact_text(text)
    start: int = compact.find("本局内")
    if start < 0:
        return None
    body: str = compact[start:]
    value: int = _extract_statement_value(body)
    qualities: tuple[Quality, ...] = _extract_qualities(body)
    cells_match: re.Match[str] | None = _CELL_COUNT_RE.search(body)

    if "平均价值" in body:
        if cells_match is not None:
            digits: str | None = cells_match.group(1)
            cells: int = (
                int(digits)
                if digits is not None
                else _CHINESE_CELL_COUNTS[cells_match.group(2)]
            )
            return CellsAvg(cells=cells, value=value, is_public=is_public)
        if len(qualities) == 1:
            return TierAvg(quality=qualities[0], value=value, is_public=is_public)
        raise ValueError(f"平均价值情报缺少唯一品质或格数：{body}")

    if "总数量" in body or "总件数" in body:
        if len(qualities) == 0:
            return TotalCount(n=value, is_public=is_public)
        if len(qualities) == 1:
            return TierCount(quality=qualities[0], n=value, is_public=is_public)
        return TierSetCount(qualities=qualities, n=value, is_public=is_public)

    if "总额" in body:
        if len(qualities) != 1:
            raise ValueError(f"总额情报缺少唯一品质：{body}")
        return TierSum(quality=qualities[0], value=value, is_public=is_public)

    if "格数" in body:
        if len(qualities) == 0:
            return TotalCells(n=value, is_public=is_public)
        if len(qualities) == 1:
            return TierCells(quality=qualities[0], n=value, is_public=is_public)
        raise ValueError(f"格数情报包含多个品质：{body}")

    raise ValueError(f"未识别的本局内情报句式：{body}")


def parse_info_window(tokens: Sequence[OcrToken]) -> InfoParseResult:
    """解析中央情报窗口的可见条目（带归属：拍卖师公开=True）。"""
    lines: list[_InfoLine] = _group_info_lines(tokens)
    observations: list[InfoObservation] = []
    issues: list[str] = []
    header: str = ""
    index: int = 0
    while index < len(lines):
        line: _InfoLine = lines[index]
        if line.is_header:
            header: str = line.text
            index += 1
            continue
        if "本局内" not in line.text:
            index += 1
            continue
        combined: str = line.text
        candidate_index: int = index
        parsed: InfoObservation | None = None
        error: str = ""
        while True:
            is_public: bool = "拍卖师公开情报" in header
            try:
                parsed: InfoObservation | None = parse_info_statement(
                    combined, is_public=is_public
                )
            except ValueError as exc:
                parsed: InfoObservation | None = None
                error: str = str(exc)
            if parsed is not None:
                break
            next_index: int = candidate_index + 1
            if next_index >= len(lines):
                break
            next_line: _InfoLine = lines[next_index]
            if next_line.is_header or "本局内" in next_line.text:
                break
            combined: str = combined + next_line.text
            candidate_index: int = next_index
        if parsed is None:
            detail: str = f"（{error}）" if error else ""
            issues.append(f"info: 无法解析情报句：{line.text}{detail}")
            index += 1
            continue
        if not header:
            issues.append(f"info: 无法确定 is_public（缺少归属标题）：{line.text}")
        if parsed not in observations:
            observations.append(parsed)
        index: int = candidate_index + 1
    return InfoParseResult(observations=tuple(observations), issues=tuple(issues))


def parse_info_observations(tokens: Sequence[OcrToken]) -> tuple[InfoObservation, ...]:
    """只返回成功解析的情报条目（丢弃 issues）。"""
    return parse_info_window(tokens).observations


def merge_info_observations(
    existing: Sequence[InfoObservation], new: Sequence[InfoObservation]
) -> tuple[InfoObservation, ...]:
    """累积合并：按值去重、保留先出现顺序。

    同一选择器但数值不同的两条观测会同时保留（不悄悄选一个），由适配层判定矛盾。
    """
    merged: list[InfoObservation] = []
    for observation in existing:
        if observation not in merged:
            merged.append(observation)
    for observation in new:
        if observation not in merged:
            merged.append(observation)
    return tuple(merged)
