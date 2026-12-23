"""OCR 文本 → 数值/枚举的纯解析器（金额、回合历史、公示值、buff、箱子等）。

约定：
- 必填数值解析失败抛 :class:`AmountParseError` 或 ``ValueError``；
- 可缺失字段用结果对象（``HistoryValue`` / ``DisplayModeResolution``）表达，
  不用 ``int | None`` 这种值类型可空标注；
- 所有金额都按整数金贝铢返回；K/M 缩写按「四舍五入到整数」换算。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from nte_auction.domain.enums import BoxType, Venue
from nte_auction.models.contracts import FieldBuff
from nte_auction.perception.observations import (
    RevealedBid,
    RevealedBidKind,
    RoundDisplayMode,
)
from nte_auction.perception.textutil import compact_text

__all__: list[str] = [
    "AmountParseError",
    "parse_money",
    "parse_countdown_seconds",
    "extract_amount_after_label",
    "parse_estimate_texts",
    "parse_estimate_number",
    "parse_assets_text",
    "parse_level_text",
    "HistoryValue",
    "parse_history_value",
    "parse_revealed_bid",
    "count_slot_header_digits",
    "DisplayModeResolution",
    "resolve_display_mode",
    "parse_field_buff",
    "parse_box_type",
    "venue_for_box",
]


class AmountParseError(ValueError):
    """金额/数字文本不符合预期格式。"""


@dataclass(frozen=True, slots=True)
class SplitAmountResult:
    """拆行金额的解析结果（避免给值类型加 | None）。"""

    ok: bool
    value: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.ok, bool):
            raise ValueError("SplitAmountResult.ok 必须是 bool")
        if not isinstance(self.value, int) or isinstance(self.value, bool) or self.value < 0:
            raise ValueError("SplitAmountResult.value 必须是非负 int")


_PLAIN_INT_RE: re.Pattern[str] = re.compile(r"^(?:0|[1-9]\d*)$")
_GROUPED_INT_RE: re.Pattern[str] = re.compile(r"^(?:0|[1-9]\d{0,2}(?:,\d{3})+)$")
_ABBREV_MONEY_RE: re.Pattern[str] = re.compile(r"^(0|[1-9]\d*)(?:\.(\d+))?([KkMm])$")
_RANK_RE: re.Pattern[str] = re.compile(r"^第([1-4])名$")
_COUNTDOWN_RE: re.Pattern[str] = re.compile(r"^(\d{1,2}):(\d{2})$")


def _clean_money_text(text: str) -> str:
    compact: str = compact_text(text)
    compact: str = compact.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-")
    while compact.endswith(("。", ".")):
        compact: str = compact[:-1]
    return compact


def parse_money(text: str) -> int:
    """解析金贝铢金额：千分位、K/M 缩写、正负号、0。

    允许 ``888.89K``→888890、``1.25M``→1250000、``2M``→2000000、
    ``-541,820``→-541820、``0``→0。带逗号时必须分组正确（避免把
    OCR 截断的 ``5,200,00`` 误当成 520000）。
    """
    raw: str = _clean_money_text(text)
    if not raw:
        raise AmountParseError("金额文本为空")
    sign: int = 1
    if raw[0] in "+-":
        if raw[0] == "-":
            sign: int = -1
        raw: str = raw[1:]
    if not raw:
        raise AmountParseError(f"金额文本无数字：{text!r}")
    if _GROUPED_INT_RE.fullmatch(raw):
        return sign * int(raw.replace(",", ""))
    if _PLAIN_INT_RE.fullmatch(raw):
        return sign * int(raw)
    match: re.Match[str] | None = _ABBREV_MONEY_RE.fullmatch(raw)
    if match is None:
        raise AmountParseError(f"不是合法金额：{text!r}")
    whole: int = int(match.group(1))
    fraction: str | None = match.group(2)
    suffix: str = match.group(3).upper()
    scale: int = 1000 if suffix == "K" else 1_000_000
    value: int = whole * scale
    if fraction is not None:
        denominator: int = 10 ** len(fraction)
        numerator: int = int(fraction) * scale
        value += (numerator + denominator // 2) // denominator
    return sign * value


def parse_countdown_seconds(text: str) -> int:
    """``mm:ss`` → 秒；格式非法抛 ValueError。"""
    compact: str = compact_text(text).strip("。.")
    match: re.Match[str] | None = _COUNTDOWN_RE.fullmatch(compact)
    if match is None:
        raise ValueError(f"不是合法的 mm:ss 倒计时：{text!r}")
    minutes: int = int(match.group(1))
    seconds: int = int(match.group(2))
    if seconds > 59:
        raise ValueError(f"倒计时秒数超过 59：{text!r}")
    return minutes * 60 + seconds


def _strip_outer_punctuation(text: str) -> str:
    """去标签后的冒号/空白和句末标点；不做“从畸形数字里挑一段”的兜底。"""
    return compact_text(text).lstrip("：:").rstrip("。.，,;；")


def _strict_money_token(text: str) -> str | None:
    """整段文本必须是唯一金额；畸形/截断数字返回 None，绝不截取尾部子串。"""
    candidate: str = _strip_outer_punctuation(text)
    if not candidate:
        return None
    try:
        parse_money(candidate)
    except AmountParseError:
        return None
    return candidate


def _split_following_amount(tail: str, following: str) -> SplitAmountResult:
    """只接受两种有据可查的拆行：重复首位（1 + 108,307）或上下行拼接（12 + 3,456）。"""
    tail_clean: str = _strip_outer_punctuation(tail)
    following_token: str | None = _strict_money_token(following)
    if following_token is None or _PLAIN_INT_RE.fullmatch(tail_clean) is None:
        return SplitAmountResult(ok=False)
    if "," not in following_token:
        return SplitAmountResult(ok=False)
    first_group: str = following_token.split(",", 1)[0]
    if first_group.startswith(tail_clean):
        return SplitAmountResult(ok=True, value=parse_money(following_token))
    try:
        return SplitAmountResult(ok=True, value=parse_money(tail_clean + following_token))
    except AmountParseError:
        return SplitAmountResult(ok=False)


def extract_amount_after_label(texts: Sequence[str], label: str) -> int:
    """在若干 OCR 文本中找「label…金额」；兼容标签与数字分属两个 token。

    例：``["当前估价：1", "108,307"]`` → 108307；
    ``["我的资产", "228,251,331"]`` → 228251331。
    """
    compacted: list[str] = []
    for text in texts:
        if isinstance(text, str) and text.strip():
            compacted.append(compact_text(text))
    for index, line in enumerate(compacted):
        position: int = line.find(label)
        if position < 0:
            continue
        tail: str = _strip_outer_punctuation(line[position + len(label):])
        following: str | None = compacted[index + 1] if index + 1 < len(compacted) else None
        if tail:
            if _PLAIN_INT_RE.fullmatch(tail) is not None and following is not None:
                # 下一行仍像数值/金额（含数字）时，它必须能按两种合法拆行之一拼接；
                # 不能对 "当前估价：1" + "108,30" 之类静默返回尾数字 1。
                if any(char.isdigit() for char in following):
                    split_result: SplitAmountResult = _split_following_amount(
                        tail, following
                    )
                    if split_result.ok:
                        return split_result.value
                    raise AmountParseError(
                        f"标签 {label!r} 后疑似续行的数字不合法：{following!r}"
                    )
            # 整段必须是金额：像 165,99 / 226,832,91 / 888.8.9K 都直接失败，
            # 绝不从畸形数字中 find 一个能解析的尾段。
            return parse_money(tail)
        if following is None:
            raise AmountParseError(f"标签 {label!r} 后没有金额：{line!r}")
        following_token: str | None = _strict_money_token(following)
        if following_token is None:
            raise AmountParseError(f"标签 {label!r} 后不是合法金额：{following!r}")
        return parse_money(following_token)
    raise AmountParseError(f"未找到标签 {label!r}")


def parse_estimate_texts(texts: Sequence[str]) -> int:
    """解析「当前估价：X」；兼容旧截图里标签行尾数字重复的拆行。"""
    value: int = extract_amount_after_label(texts, "估价")
    if value < 0 or value > 999_999_999:
        raise AmountParseError(f"当前估价超出合理范围：{value}")
    return value


_ESTIMATE_NUMBER_RE: re.Pattern[str] = re.compile(
    r"(?:0|[1-9]\d{0,2}(?:,\d{3})+|[1-9]\d*)"
)


def parse_estimate_number(text: str) -> int:
    """解析「当前估价」纯数字区域，只取第一段合法整数金额。

    ``ESTIMATE_REGION`` 已改为只裁数字，不再要求“估价”标签。区域右沿偶尔会
    带入背景装饰字（如 ``411,8437UM``、``12,392GUR``），因此取第一段合法金额，
    忽略尾随噪声；千分位必须分组正确，负数、空串和超过 999,999,999 一律拒绝。
    """
    raw: str = compact_text(text)
    match: re.Match[str] | None = _ESTIMATE_NUMBER_RE.search(raw)
    if match is None:
        raise AmountParseError(f"不是合法的当前估价数字：{text!r}")
    value: int = int(match.group(0).replace(",", ""))
    if value > 999_999_999:
        raise AmountParseError(f"当前估价超出合理范围：{value}")
    return value


def parse_assets_text(text: str) -> int:
    """解析「我的资产 X」（可直接传带标签文本或纯数字）。"""
    compact: str = compact_text(text)
    if "资产" in compact:
        value: int = extract_amount_after_label([text], "资产")
    else:
        value: int = parse_money(compact)
    if value < 0:
        raise AmountParseError(f"资产不能为负：{value}")
    return value


def parse_level_text(text: str) -> int:
    """举报界面等级圆标 OCR 文本 → 0..999；只接受纯数字，歧义字形不猜成 0。"""
    compact: str = compact_text(text).strip("。.")
    if not compact:
        raise ValueError("等级文本为空")
    if not compact.isdigit():
        raise ValueError(f"不是合法等级：{text!r}")
    if len(compact) > 3:
        raise ValueError(f"等级位数过多：{text!r}")
    value: int = int(compact)
    if value > 999:
        raise ValueError(f"等级超出 0..999：{value}")
    return value


@dataclass(frozen=True, slots=True)
class HistoryValue:
    """一条左侧历史槽的解析结果：缺省/非法时 ``ok=False``。"""

    ok: bool
    value: int = 0
    is_rank: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.ok, bool):
            raise ValueError("HistoryValue.ok 必须是 bool")
        if not isinstance(self.value, int) or isinstance(self.value, bool) or self.value < 0:
            raise ValueError(f"HistoryValue.value 必须是非负 int：{self.value!r}")
        if not isinstance(self.is_rank, bool):
            raise ValueError("HistoryValue.is_rank 必须是 bool")


def parse_history_value(
    text: str, *, allow_small_int: bool = False
) -> HistoryValue:
    """左侧历史槽文本 → 金额或名次（天黑了）。

    只接受严格合法的模式：
    - 名次：``第1名``..``第4名``；
    - 金额：``0``、千分位整数、K/M 缩写、>=4 位纯数字；
      ``allow_small_int=True`` 时另接受 1..999 的正常十进制整数（游戏允许
      最小 1 的正式出价；P7 实机 R2 历史槽出现真实「1」）。
    空槽的 ``S`` / ``3`` / ``C`` / ``1`` / ``N688`` / ``G90K`` 等一律 ``ok=False``。
    """
    compact: str = compact_text(text).strip("。.")
    if not compact:
        return HistoryValue(ok=False)
    rank_match: re.Match[str] | None = _RANK_RE.fullmatch(compact)
    if rank_match is not None:
        return HistoryValue(ok=True, value=int(rank_match.group(1)), is_rank=True)
    if compact == "0":
        return HistoryValue(ok=True, value=0, is_rank=False)
    if _GROUPED_INT_RE.fullmatch(compact):
        return HistoryValue(ok=True, value=int(compact.replace(",", "")), is_rank=False)
    if _ABBREV_MONEY_RE.fullmatch(compact):
        return HistoryValue(ok=True, value=parse_money(compact), is_rank=False)
    if _PLAIN_INT_RE.fullmatch(compact):
        if len(compact) >= 4:
            return HistoryValue(ok=True, value=int(compact), is_rank=False)
        if allow_small_int and compact[0] != "0":
            small_value: int = int(compact)
            if 1 <= small_value <= 999:
                return HistoryValue(ok=True, value=small_value, is_rank=False)
    return HistoryValue(ok=False)


def parse_revealed_bid(player_index: int, text: str) -> RevealedBid | None:
    """公示动画中的一个值 → RevealedBid；不是合法金额/名次返回 None。"""
    compact: str = compact_text(text).strip("。.")
    if not compact:
        return None
    rank_match: re.Match[str] | None = _RANK_RE.fullmatch(compact)
    if rank_match is not None:
        return RevealedBid(
            player_index=player_index,
            kind=RevealedBidKind.RANK,
            text=compact,
            amount=0,
            rank=int(rank_match.group(1)),
        )
    amount: int = -1
    if compact == "0":
        amount: int = 0
    elif _GROUPED_INT_RE.fullmatch(compact):
        amount: int = int(compact.replace(",", ""))
    elif _ABBREV_MONEY_RE.fullmatch(compact):
        amount: int = parse_money(compact)
    elif _PLAIN_INT_RE.fullmatch(compact) and len(compact) >= 4:
        amount: int = int(compact)
    if amount < 0:
        return None
    return RevealedBid(
        player_index=player_index,
        kind=RevealedBidKind.AMOUNT,
        text=compact,
        amount=amount,
        rank=0,
    )


def count_slot_header_digits(texts: Sequence[str]) -> int:
    """统计槽位表头带里 1..5 的出现次数（先 NFKC，兼容 ①② 等）。"""
    count: int = 0
    for text in texts:
        compact: str = compact_text(text)
        for char in compact:
            if char in "12345":
                count += 1
    return count


@dataclass(frozen=True, slots=True)
class DisplayModeResolution:
    """左侧列表显示模式判定结果（含已解析的公示值，长度固定 4）。"""

    mode: RoundDisplayMode
    revealed_bids: tuple[RevealedBid | None, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.mode, RoundDisplayMode):
            raise ValueError(f"DisplayModeResolution.mode 非法：{self.mode!r}")
        if not isinstance(self.revealed_bids, tuple) or len(self.revealed_bids) != 4:
            raise ValueError("DisplayModeResolution.revealed_bids 必须是长度 4 的 tuple")


def resolve_display_mode(
    slot_band_texts: Sequence[str],
    reveal_texts: Sequence[str],
    full_slot_digit_count: int = 0,
) -> DisplayModeResolution:
    """由槽位表头带与公示值区的 rec-only 文本判定显示模式。

    - 槽位表头带出现多个 1..5（或全图 token 里有 >=2 个独立 1..5）→ NORMAL；
    - 否则为公示动画：四个位置都有效 → BID_REVEAL_COMPLETE，否则 PARTIAL。
    """
    digits: int = count_slot_header_digits(slot_band_texts)
    if digits >= 2 or full_slot_digit_count >= 2:
        return DisplayModeResolution(
            mode=RoundDisplayMode.NORMAL,
            revealed_bids=(None, None, None, None),
        )
    revealed: list[RevealedBid | None] = []
    for index in range(4):
        text: str = reveal_texts[index] if index < len(reveal_texts) else ""
        revealed.append(parse_revealed_bid(index, text))
    valid: int = sum(1 for bid in revealed if bid is not None)
    if valid == 4:
        return DisplayModeResolution(
            mode=RoundDisplayMode.BID_REVEAL_COMPLETE,
            revealed_bids=tuple(revealed),
        )
    return DisplayModeResolution(
        mode=RoundDisplayMode.BID_REVEAL_PARTIAL,
        revealed_bids=tuple(revealed),
    )


def parse_field_buff(text: str) -> FieldBuff | None:
    """场地条件文案 → FieldBuff；识别不到返回 None。

    感叹号在 NFKC 后计数（只数「加倍」之后的 ``!``）；>=2 视作金色加倍。
    仅识别到「加倍」但看不到感叹号时返回 None（不猜紫/金）。
    """
    compact: str = compact_text(text)
    if not compact:
        return None
    if "天黑了" in compact:
        return FieldBuff.DARK
    if "闪耀之心" in compact or "闪耀" in compact:
        return FieldBuff.SHINING_HEART
    if "福利多多" in compact:
        return FieldBuff.WELFARE
    if "一首" in compact and any(mark in compact for mark in "情报報"):
        return FieldBuff.ONE_INTEL
    if "标准" in compact:
        return FieldBuff.STANDARD
    if "加倍" in compact:
        tail: str = compact[compact.find("加倍"):]
        marks: int = tail.count("!")
        if marks >= 2:
            return FieldBuff.GOLD_DOUBLE
        if marks == 1:
            return FieldBuff.PURPLE_DOUBLE
        return None
    return None


_BOX_KEYWORD_FALLBACK: tuple[tuple[str, BoxType], ...] = (
    ("浸水", BoxType.SHELL_SOAKED),
    ("破损", BoxType.SHELL_DAMAGED),
    ("无名", BoxType.SHELL_NAMELESS),
    ("螺钿", BoxType.CORAL_MOTHER_OF_PEARL),
    ("琉璃", BoxType.CORAL_GLAZED),
    ("美食", BoxType.CORAL_GOURMET),
    ("机械", BoxType.CORAL_MECHANICAL),
    ("皮制", BoxType.CORAL_LEATHER),
    ("实木", BoxType.CORAL_SOLID_WOOD),
    ("璀璨", BoxType.PEARL_BRIGHT),
    ("精工", BoxType.PEARL_FINE),
    ("奇趣", BoxType.PEARL_QUIRKY),
    ("古典", BoxType.PEARL_CLASSICAL),
    ("锈蚀", BoxType.PEARL_RUSTED),
)


def parse_box_type(text: str) -> BoxType | None:
    """货箱文案（可带「（…概率提升）」后缀）→ BoxType；不认识返回 None。"""
    compact: str = compact_text(text)
    if not compact:
        return None
    for box in BoxType:
        if compact_text(box.value) in compact:
            return box
    if "完整" in compact:
        if "保险箱" in compact:
            return BoxType.PEARL_COMPLETE
        if "包裹" in compact:
            return BoxType.SHELL_COMPLETE
    for keyword, box in _BOX_KEYWORD_FALLBACK:
        if keyword in compact:
            return box
    return None


def venue_for_box(box: BoxType) -> Venue:
    """由货箱容器字推会场：保险箱→真珠场，宝箱→珊瑚场，包裹→海贝场。"""
    name: str = box.value
    if "保险箱" in name:
        return Venue.PEARL
    if "宝箱" in name:
        return Venue.CORAL
    if "包裹" in name:
        return Venue.SEA_SHELL
    raise ValueError(f"无法从货箱名判断会场：{name!r}")
