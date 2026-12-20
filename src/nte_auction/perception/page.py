"""页面/弹层分类与回合号解析（纯函数，只依赖 OCR token）。

规则来自对 35 张截图的核对；优先级固定为：
EXIT_CONFIRM → REPORT → AUCTION_SETTLEMENT → AUCTION_ROUND →
AUCTION_HOME → GAME_MAIN → UNKNOWN。

``confidence`` 是规则命中强度的启发式分（不是统计校准概率）：
基础分按规则强弱给定，命中信号越多略高；UNKNOWN 为 0。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum

from nte_auction.domain.enums import PageKind, Venue
from nte_auction.perception.ocr import OcrToken
from nte_auction.perception.textutil import compact_text, tokens_compact


class HomeOverlay(Enum):
    """拍卖主界面上的弹层/对话框。"""

    NONE = "none"
    VENUE_SELECT = "venue_select"
    INSTRUMENT_GROUP = "instrument_group"
    REFILL_CONFIRM = "refill_confirm"
    START_CONFIRM = "start_confirm"


class RoundOverlay(Enum):
    """回合页上叠加的弹层（退出确认是独立 PageKind.EXIT_CONFIRM）。"""

    NONE = "none"
    BID_ENTRY = "bid_entry"
    INSTRUMENT_LIST = "instrument_list"


@dataclass(frozen=True, slots=True)
class PageMatch:
    """页面分类结果；``round_no`` 仅在 AUCTION_ROUND 时有效（其余为 0）。"""

    page: PageKind
    round_no: int
    confidence: float
    signals: tuple[str, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.page, PageKind):
            raise ValueError(f"PageMatch.page 必须是 PageKind：{self.page!r}")
        if not isinstance(self.round_no, int) or isinstance(self.round_no, bool):
            raise ValueError(f"PageMatch.round_no 必须是 int：{self.round_no!r}")
        if self.round_no < 0:
            raise ValueError(f"PageMatch.round_no 不能为负：{self.round_no}")
        if self.page is PageKind.AUCTION_ROUND:
            if not 1 <= self.round_no <= 6:
                raise ValueError(f"回合页的 round_no 必须在 1..6：{self.round_no}")
        elif self.round_no != 0:
            raise ValueError(f"非回合页的 round_no 必须为 0：{self.round_no}")


@dataclass(frozen=True, slots=True)
class RoundNumberMatch:
    """回合号正则命中结果：round_no（1..6）与命中的原文片段。"""

    round_no: int
    text: str

    def __post_init__(self) -> None:
        if not isinstance(self.round_no, int) or isinstance(self.round_no, bool):
            raise ValueError(f"RoundNumberMatch.round_no 必须是 int：{self.round_no!r}")
        if not 1 <= self.round_no <= 6:
            raise ValueError(f"RoundNumberMatch.round_no 必须在 1..6：{self.round_no}")
        if not isinstance(self.text, str) or not self.text:
            raise ValueError("RoundNumberMatch.text 不能为空")


_ROUND_PATTERN: re.Pattern[str] = re.compile(r"竞拍第([1-6一二三四五六])回合")
_CHINESE_ROUNDS: dict[str, int] = {
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
}
_CURRENT_VENUE_PATTERN: re.Pattern[str] = re.compile(r"当前[:：]?(海贝场|珊瑚场|真珠场)")
_VENUE_BY_TEXT: dict[str, Venue] = {venue.value: venue for venue in Venue}

_HOME_KEYWORDS: tuple[str, ...] = (
    "开始匹配",
    "请选择一个拍卖场",
    "仪器组合",
    "内含下列仪器",
    "一键补全",
    "匹配成功后将扣除入场费",
    "是否消耗",
    "选择会场",
    "匿名模式",
)

_GAME_MAIN_KEYWORDS: tuple[str, ...] = (
    "大世界",
    "打开地图",
    "都市闲趣",
    "新赫兰德区",
    "足迹点",
    "进入慢走模式",
    "异象委托",
    "大亨计划激励金",
    "都市传说",
)

_EXIT_SIGNALS: tuple[str, ...] = (
    "确认退出",
    "是否退出当前竞拍",
    "退出将视为放弃竞拍",
)


def find_round_number(text: str) -> RoundNumberMatch | None:
    """在文本中找「竞拍第N回合」；N 支持 1..6 与中文数字，全/半角与空格容错。

    返回 None 表示没有命中（不使用魔法数字）。
    """
    compact: str = compact_text(text)
    match: re.Match[str] | None = _ROUND_PATTERN.search(compact)
    if match is None:
        return None
    token: str = match.group(1)
    if token in _CHINESE_ROUNDS:
        round_no: int = _CHINESE_ROUNDS[token]
    else:
        round_no: int = int(token)
    return RoundNumberMatch(round_no=round_no, text=match.group(0))


def match_round_number(text: str) -> int:
    """解析「竞拍第N回合」为 1..6；解析失败返回 0（0 不是合法回合号）。"""
    found: RoundNumberMatch | None = find_round_number(text)
    if found is None:
        return 0
    return found.round_no


def find_current_venue(text: str) -> Venue | None:
    """从「当前：真珠场」这类文案里取当前会场；找不到返回 None。"""
    compact: str = compact_text(text)
    match: re.Match[str] | None = _CURRENT_VENUE_PATTERN.search(compact)
    if match is None:
        return None
    return _VENUE_BY_TEXT[match.group(1)]


def _unique_signals(signals: Sequence[str]) -> tuple[str, ...]:
    unique: list[str] = []
    for signal in signals:
        if signal not in unique:
            unique.append(signal)
    return tuple(unique)


def _page_match(
    page: PageKind,
    round_no: int,
    base_confidence: float,
    signals: Sequence[str],
) -> PageMatch:
    unique: tuple[str, ...] = _unique_signals(signals)
    bump: float = 0.01 * max(0, len(unique) - 1)
    confidence: float = min(1.0, base_confidence + bump)
    return PageMatch(
        page=page,
        round_no=round_no,
        confidence=confidence,
        signals=unique,
    )


def _report_signals(tokens: Sequence[OcrToken], text: str) -> list[str]:
    signals: list[str] = []
    if "玩家列表" in text:
        signals.append("玩家列表")
    report_count: int = 0
    uid_count: int = 0
    for token in tokens:
        token_text: str = compact_text(token.text)
        if "举报" in token_text:
            report_count += 1
        if "uid" in token_text.lower():
            uid_count += 1
    if report_count >= 2 and uid_count >= 2:
        signals.append(f"举报×{report_count}")
        signals.append(f"UID×{uid_count}")
    return signals


def _home_signals(text: str) -> list[str]:
    signals: list[str] = []
    for keyword in _HOME_KEYWORDS:
        if keyword in text:
            signals.append(keyword)
    match: re.Match[str] | None = _CURRENT_VENUE_PATTERN.search(text)
    if match is not None:
        signals.append(match.group(0))
    return signals


def _exit_signals(text: str) -> list[str]:
    signals: list[str] = []
    for keyword in _EXIT_SIGNALS:
        if keyword in text:
            signals.append(keyword)
    return signals


def _settlement_signals(text: str) -> list[str]:
    signals: list[str] = []
    for keyword in ("竞拍结束", "最终成交价", "实际价值", "竞拍表现"):
        if keyword in text:
            signals.append(keyword)
    return signals


def _is_settlement(text: str) -> bool:
    if "竞拍结束" in text:
        return True
    if "最终成交价" in text and "实际价值" in text:
        return True
    return "竞拍表现" in text


def _game_main_signals(text: str) -> list[str]:
    signals: list[str] = []
    for keyword in _GAME_MAIN_KEYWORDS:
        if keyword in text:
            signals.append(keyword)
    return signals


def classify_page(tokens: Sequence[OcrToken]) -> PageMatch:
    """按固定优先级把一页 OCR token 分类为 PageKind（并解析回合号）。"""
    text: str = tokens_compact(tokens)

    exit_signals: list[str] = _exit_signals(text)
    if exit_signals:
        return _page_match(PageKind.EXIT_CONFIRM, 0, 0.98, exit_signals)

    report_signals: list[str] = _report_signals(tokens, text)
    if report_signals:
        return _page_match(PageKind.REPORT, 0, 0.97, report_signals)

    settlement_signals: list[str] = _settlement_signals(text)
    if _is_settlement(text):
        return _page_match(PageKind.AUCTION_SETTLEMENT, 0, 0.98, settlement_signals)

    round_match: RoundNumberMatch | None = find_round_number(text)
    if round_match is not None:
        return _page_match(
            PageKind.AUCTION_ROUND,
            round_match.round_no,
            0.99,
            (round_match.text,),
        )

    home_signals: list[str] = _home_signals(text)
    if home_signals:
        return _page_match(PageKind.AUCTION_HOME, 0, 0.95, home_signals)

    game_main_signals: list[str] = _game_main_signals(text)
    if game_main_signals:
        return _page_match(PageKind.GAME_MAIN, 0, 0.90, game_main_signals)

    return PageMatch(
        page=PageKind.UNKNOWN,
        round_no=0,
        confidence=0.0,
        signals=(),
    )


def classify_home_overlay(tokens: Sequence[OcrToken]) -> HomeOverlay:
    """拍卖主界面/其弹层的细分；判定顺序避免把仪器组页的一键补全按钮当确认框。

    主页未装备仪器组时只显示占位文案「请选择仪器组合」，它不是弹层：真正的
    仪器组弹层必须有「内含下列仪器」等强证据（或「仪器组合」标题 + 已使用/
    剩余等弹层元素）。只有「仪器组合」字样一律不判 INSTRUMENT_GROUP。
    """
    text: str = tokens_compact(tokens)
    if "请选择一个拍卖场" in text:
        return HomeOverlay.VENUE_SELECT
    has_group_title: bool = "仪器组合" in text and "请选择仪器组合" not in text
    if "内含下列仪器" in text or (has_group_title and ("已使用" in text or "剩余" in text)):
        return HomeOverlay.INSTRUMENT_GROUP
    if "一键补全" in text:
        return HomeOverlay.REFILL_CONFIRM
    if "匹配成功后将扣除入场费" in text:
        return HomeOverlay.START_CONFIRM
    if "入场费" in text and "是否继续" in text:
        return HomeOverlay.START_CONFIRM
    return HomeOverlay.NONE


def classify_round_overlay(tokens: Sequence[OcrToken]) -> RoundOverlay:
    """回合页里的弹层：仪器列表 / 出价输入层（确认出价 + 请输入你愿意出的价格）。

    两个弹层互斥；「仪器列表」先判，即使 OCR 同时带出价层文字也不会把仪器列表
    误当 BID_ENTRY。
    """
    text: str = tokens_compact(tokens)
    if "仪器列表" in text:
        return RoundOverlay.INSTRUMENT_LIST
    if "确认出价" in text and "请输入你愿意出的价格" in text:
        return RoundOverlay.BID_ENTRY
    return RoundOverlay.NONE
