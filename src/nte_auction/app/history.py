"""P6“对局数据”页的纯应用层：筛选项、历史筛选表单与只读查询服务。

本模块不依赖 PySide6/Qt，也不导入具体 ``SqliteGameStore`` 类；只通过
``HistoryReader`` 协议消费 ``list_games`` / ``get_game`` / ``item_occurrences``
三个只读接口，便于注入真实存储或测试替身。

时间口径（重要）：
- 界面上的“完成日期 / 开始日期”是**本地自然日闭区间**：起始日从当天
  ``00:00:00.000000`` 起，结束日到当天 ``23:59:59.999999`` 止，两端都包含；
- 本地日期先按 ``local_tz``（``datetime.tzinfo``，或 ``None`` 表示本地系统当前
  时区）解释，再转成 UTC aware 的 ``datetime`` 传给存储层的 ``GameFilter``；
- 目标运行环境 ``Asia/Shanghai`` 无夏令时。``local_tz=None`` 时取调用时刻
  ``datetime.now().astimezone().tzinfo``（本地系统当前固定偏移）；若运行环境可能
  有夏令时，调用方应显式传入 ``zoneinfo.ZoneInfo``（Windows 上需先安装
  ``tzdata``，本环境 .venv 未安装，DST 分支未实测），起止两端各自按当日实际偏移
  换算。本页不对不存在的本地时间做额外裁剪，也绝不把 naive ``datetime`` 传给
  存储层。

数值口径：金额/收益范围是闭区间；表单用 ``IntDraft``（显式 ``has_value`` +
``value``）表达“未设置”，``0`` 是合法边界值。金额范围留空时传给存储层的
``GameFilter`` 对应字段为 ``None``，不会误传 ``IntRange.all()``，因此未设置金额
条件时退出局仍会出现；一旦设置任一金额范围，退出局按其 NULL 语义不参与匹配
（由存储层保证）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone, tzinfo
from typing import Protocol

from nte_auction.domain.enums import BoxType, Venue
from nte_auction.domain.records import GameRecord
from nte_auction.models.bidding import AssistantRole
from nte_auction.models.catalog import CatalogItem, JsonCatalog
from nte_auction.models.contracts import FieldBuff
from nte_auction.storage import (
    MAX_PAGE_SIZE,
    MAX_SQLITE_INT,
    MIN_SQLITE_INT,
    GameFilter,
    GamePage,
    HistoryOutcome,
    IntRange,
    ItemOccurrence,
)

__all__: list[str] = [
    "FilterOption",
    "HistoryFilterDraft",
    "HistoryFilterError",
    "HistoryFilterOptions",
    "HistoryPageResult",
    "HistoryReader",
    "HistoryService",
    "IntDraft",
    "build_game_filter",
    "local_date_to_utc_bounds",
    "parse_optional_int",
    "resolve_local_timezone",
]

_INT_TEXT_PATTERN: re.Pattern[str] = re.compile(r"[+-]?[0-9]+")


@dataclass(frozen=True, slots=True)
class FilterOption:
    """筛选项：``value`` 是存储层使用的稳定值，``label`` 是界面中文标签。"""

    value: str
    label: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or not self.value:
            raise ValueError("FilterOption.value 必须是非空 str")
        if not isinstance(self.label, str) or not self.label:
            raise ValueError("FilterOption.label 必须是非空 str")


@dataclass(frozen=True, slots=True)
class HistoryFilterOptions:
    """历史页下拉框的模型选项；“不限”由 UI 追加，不放在这里。

    由装配层从模型目录构造后传给 ``HistoryPage``；本模块不读模型注册表。
    """

    valuation_models: tuple[FilterOption, ...] = ()
    valuation_configs: tuple[FilterOption, ...] = ()
    bidding_models: tuple[FilterOption, ...] = ()

    def __post_init__(self) -> None:
        for name, options in (
            ("HistoryFilterOptions.valuation_models", self.valuation_models),
            ("HistoryFilterOptions.valuation_configs", self.valuation_configs),
            ("HistoryFilterOptions.bidding_models", self.bidding_models),
        ):
            if not isinstance(options, tuple):
                raise ValueError(f"{name} 必须是 tuple")
            seen: set[str] = set()
            for option in options:
                if not isinstance(option, FilterOption):
                    raise ValueError(f"{name} 元素必须是 FilterOption")
                if option.value in seen:
                    raise ValueError(f"{name} 的 value 不能重复：{option.value!r}")
                seen.add(option.value)


class HistoryFilterError(ValueError):
    """筛选表单校验错误。

    - ``field``：稳定的字段名（如 ``deal_price_min`` / ``finished_from``）；
    - ``label``：中文可定位字段名（如“成交价最小值”“完成日期”）；
    - ``detail``：中文原因。

    ``str(exc)`` 为 ``“{label}：{detail}”``，UI 直接展示即可定位到具体字段。
    """

    field: str
    label: str
    detail: str

    def __init__(self, field: str, label: str, detail: str) -> None:
        self.field = field
        self.label = label
        self.detail = detail
        super().__init__(f"{label}：{detail}")


@dataclass(frozen=True, slots=True)
class IntDraft:
    """表单里的可选整数：``has_value=False`` 表示未设置，``value=0`` 是合法值。"""

    value: int = 0
    has_value: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.value, int) or isinstance(self.value, bool):
            raise ValueError("IntDraft.value 必须是 int")
        if not isinstance(self.has_value, bool):
            raise ValueError("IntDraft.has_value 必须是 bool")

    @classmethod
    def unset(cls) -> IntDraft:
        """未设置（相当于界面输入框留空）。"""
        return cls()

    @classmethod
    def of(cls, value: int) -> IntDraft:
        """设置一个明确的值（包括 0 与负数，合法性由区间构造时按字段校验）。"""
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError("IntDraft.of 需要 int")
        return cls(value=value, has_value=True)


@dataclass(frozen=True, slots=True)
class HistoryFilterDraft:
    """“对局数据”筛选表单的不可变值对象。

    - 日期字段为本地自然日（``datetime.date``，闭区间），``None`` 表示不限；
    - 枚举/模型字段 ``None`` 表示不限；模型字段的空串按不限处理；
    - 金额/收益为 ``IntDraft``（显式 ``has_value`` + ``value``），闭区间。
    """

    finished_from: date | None = None
    finished_to: date | None = None
    started_from: date | None = None
    started_to: date | None = None
    venue: Venue | None = None
    assistant: AssistantRole | None = None
    box: BoxType | None = None
    buff: FieldBuff | None = None
    valuation_model_id: str | None = None
    valuation_config: str | None = None
    bidding_model_id: str | None = None
    outcome: HistoryOutcome | None = None
    deal_price_min: IntDraft = field(default_factory=IntDraft)
    deal_price_max: IntDraft = field(default_factory=IntDraft)
    actual_value_min: IntDraft = field(default_factory=IntDraft)
    actual_value_max: IntDraft = field(default_factory=IntDraft)
    profit_loss_min: IntDraft = field(default_factory=IntDraft)
    profit_loss_max: IntDraft = field(default_factory=IntDraft)

    @classmethod
    def empty(cls) -> HistoryFilterDraft:
        """空表单：全部不限。"""
        return cls()


class HistoryReader(Protocol):
    """只读历史库协议；``SqliteGameStore`` 与测试替身均按此注入。"""

    def list_games(
        self, query: GameFilter | None, *, limit: int, offset: int
    ) -> GamePage:
        """按完成时间倒序返回一页摘要。"""
        ...

    def get_game(self, game_id: str) -> GameRecord | None:
        """读取完整结构化详情；不存在返回 ``None``。"""
        ...

    def item_occurrences(
        self, query: GameFilter | None
    ) -> tuple[ItemOccurrence, ...]:
        """按同一筛选统计最终真值网格里的藏品出现次数。"""
        ...


@dataclass(frozen=True, slots=True)
class HistoryPageResult:
    """一页历史列表 + 同一筛选下**全部匹配对局**的真值藏品统计。

    ``occurrences`` 来自 ``item_occurrences(filter)``，跨页统计，不是仅当前页。
    """

    filter: GameFilter
    page: GamePage
    occurrences: tuple[ItemOccurrence, ...]


def resolve_local_timezone(local_tz: tzinfo | None = None) -> tzinfo:
    """解析本地时区口径。

    - 传入 ``tzinfo`` 时原样使用（可传 ``timezone(timedelta(hours=8))`` 或
      ``zoneinfo.ZoneInfo``）；
    - ``None`` 时取 ``datetime.now().astimezone().tzinfo``，即本机当前时区的
      固定偏移（目标环境 Asia/Shanghai 无夏令时，口径稳定）。
    """

    if local_tz is not None:
        if not isinstance(local_tz, tzinfo):
            raise HistoryFilterError(
                "local_tz", "本地时区", "必须是 datetime.tzinfo 或 None"
            )
        return local_tz
    detected: tzinfo | None = datetime.now().astimezone().tzinfo
    if detected is None:
        raise HistoryFilterError(
            "local_tz", "本地时区", "无法确定本地系统时区，请在系统中设置时区"
        )
    return detected


def local_date_to_utc_bounds(
    day: date, local_tz: tzinfo | None = None
) -> tuple[datetime, datetime]:
    """把本地自然日转成 UTC aware 的闭区间 ``(当天 00:00:00.000000, 当天 23:59:59.999999)``。

    ``local_tz`` 口径见 :func:`resolve_local_timezone`。返回值都是
    ``timezone.utc`` 的 aware ``datetime``，可直接进入 ``GameFilter``；两端均含。
    若传入带夏令时的时区，起止各自按该日期当天的实际偏移换算。
    """

    if not isinstance(day, date) or isinstance(day, datetime):
        raise HistoryFilterError(
            "date", "日期", "必须是 datetime.date（本地自然日，不含时间）"
        )
    zone: tzinfo = resolve_local_timezone(local_tz)
    local_start: datetime = datetime.combine(day, time.min, tzinfo=zone)
    local_end: datetime = datetime.combine(day, time.max, tzinfo=zone)
    if local_start.utcoffset() is None or local_end.utcoffset() is None:
        raise HistoryFilterError(
            "local_tz", "本地时区", "无法获取该日期的本地 UTC 偏移"
        )
    start_utc: datetime = local_start.astimezone(timezone.utc)
    end_utc: datetime = local_end.astimezone(timezone.utc)
    return (start_utc, end_utc)


def parse_optional_int(
    text: str,
    *,
    field: str,
    label: str,
    allow_negative: bool = True,
) -> IntDraft:
    """把界面文本解析为可选整数：空串/纯空白=未设置；不合法则抛字段错误。

    只接受十进制整数文本（可带正负号）；不接受小数、科学计数法、千分位、下划线
    或全角数字，且**不静默截断/改写**。范围限制为 SQLite signed 64-bit
    （``MIN_SQLITE_INT..MAX_SQLITE_INT``），越界直接报错。``allow_negative=False``
    时负数报错（成交价/实际价值用）；收益允许负数。
    """

    if not isinstance(text, str):
        raise HistoryFilterError(field, label, "必须是文本")
    stripped: str = text.strip()
    if not stripped:
        return IntDraft.unset()
    if _INT_TEXT_PATTERN.fullmatch(stripped) is None:
        raise HistoryFilterError(field, label, f"必须是整数，实际为“{stripped}”")
    value: int = int(stripped, 10)
    if not allow_negative and value < 0:
        raise HistoryFilterError(field, label, "不能为负数")
    if value < MIN_SQLITE_INT or value > MAX_SQLITE_INT:
        raise HistoryFilterError(
            field,
            label,
            f"超出可存储的 64 位整数范围（{MIN_SQLITE_INT}..{MAX_SQLITE_INT}）",
        )
    return IntDraft.of(value)


def _ensure_draft_date(value: date | None, *, field: str, label: str) -> None:
    if value is None:
        return
    if not isinstance(value, date) or isinstance(value, datetime):
        raise HistoryFilterError(field, label, "必须是 datetime.date（不含时间）")


def _optional_text(value: str | None, *, field: str, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise HistoryFilterError(field, label, "必须是非空文本或 None")
    stripped: str = value.strip()
    if not stripped:
        return None
    return stripped


def _build_int_range(
    minimum: IntDraft,
    maximum: IntDraft,
    *,
    field: str,
    label: str,
    item_label: str,
    allow_negative: bool,
) -> IntRange | None:
    """把显式最小/最大值转为存储层 ``IntRange``；未设置返回 ``None``。"""

    if not isinstance(minimum, IntDraft) or not isinstance(maximum, IntDraft):
        raise HistoryFilterError(field, label, "区间边界必须是 IntDraft")
    min_label: str = f"{item_label}最小值"
    max_label: str = f"{item_label}最大值"
    low: int = 0
    low_set: bool = False
    high: int = 0
    high_set: bool = False
    if minimum.has_value:
        low = minimum.value
        low_set = True
        if not allow_negative and low < 0:
            raise HistoryFilterError(f"{field}_min", min_label, "不能为负数")
        if not MIN_SQLITE_INT <= low <= MAX_SQLITE_INT:
            raise HistoryFilterError(
                f"{field}_min", min_label, "超出可存储的 64 位整数范围"
            )
    if maximum.has_value:
        high = maximum.value
        high_set = True
        if not allow_negative and high < 0:
            raise HistoryFilterError(f"{field}_max", max_label, "不能为负数")
        if not MIN_SQLITE_INT <= high <= MAX_SQLITE_INT:
            raise HistoryFilterError(
                f"{field}_max", max_label, "超出可存储的 64 位整数范围"
            )
    if low_set and high_set and low > high:
        raise HistoryFilterError(field, label, "最小值不能大于最大值")
    if low_set and high_set:
        return IntRange.between(low, high)
    if low_set:
        return IntRange.at_least(low)
    if high_set:
        return IntRange.at_most(high)
    return None


def build_game_filter(
    draft: HistoryFilterDraft, *, local_tz: tzinfo | None = None
) -> GameFilter:
    """把表单草稿校验并转换为存储层只读 ``GameFilter``。

    校验失败抛 :class:`HistoryFilterError`（中文 ``label`` + 稳定 ``field``）。
    日期按 ``local_tz``（默认本机本地时区）自然日闭区间转 UTC aware；区间留空对应
    ``None``；所有条件 AND 组合。此函数不访问数据库。
    """

    if not isinstance(draft, HistoryFilterDraft):
        raise HistoryFilterError("draft", "筛选条件", "必须是 HistoryFilterDraft")
    zone: tzinfo = resolve_local_timezone(local_tz)

    _ensure_draft_date(draft.finished_from, field="finished_from", label="完成日期起")
    _ensure_draft_date(draft.finished_to, field="finished_to", label="完成日期止")
    _ensure_draft_date(draft.started_from, field="started_from", label="开始日期起")
    _ensure_draft_date(draft.started_to, field="started_to", label="开始日期止")
    if (
        draft.finished_from is not None
        and draft.finished_to is not None
        and draft.finished_from > draft.finished_to
    ):
        raise HistoryFilterError(
            "finished_from", "完成日期", "起始日期不能晚于结束日期"
        )
    if (
        draft.started_from is not None
        and draft.started_to is not None
        and draft.started_from > draft.started_to
    ):
        raise HistoryFilterError(
            "started_from", "开始日期", "起始日期不能晚于结束日期"
        )

    finished_from_utc: datetime | None = None
    finished_to_utc: datetime | None = None
    if draft.finished_from is not None:
        finished_from_utc, _ = local_date_to_utc_bounds(draft.finished_from, zone)
    if draft.finished_to is not None:
        _, finished_to_utc = local_date_to_utc_bounds(draft.finished_to, zone)
    started_from_utc: datetime | None = None
    started_to_utc: datetime | None = None
    if draft.started_from is not None:
        started_from_utc, _ = local_date_to_utc_bounds(draft.started_from, zone)
    if draft.started_to is not None:
        _, started_to_utc = local_date_to_utc_bounds(draft.started_to, zone)

    venue: Venue | None = draft.venue
    if venue is not None and not isinstance(venue, Venue):
        raise HistoryFilterError("venue", "场地", "取值非法")
    assistant: AssistantRole | None = draft.assistant
    if assistant is not None and not isinstance(assistant, AssistantRole):
        raise HistoryFilterError("assistant", "角色", "取值非法")
    box: BoxType | None = draft.box
    if box is not None and not isinstance(box, BoxType):
        raise HistoryFilterError("box", "箱子", "取值非法")
    buff: FieldBuff | None = draft.buff
    if buff is not None and not isinstance(buff, FieldBuff):
        raise HistoryFilterError("buff", "场地 buff", "取值非法")
    outcome: HistoryOutcome | None = draft.outcome
    if outcome is not None and not isinstance(outcome, HistoryOutcome):
        raise HistoryFilterError("outcome", "结果", "取值非法")

    valuation_model_id: str | None = _optional_text(
        draft.valuation_model_id, field="valuation_model_id", label="估价模型"
    )
    valuation_config: str | None = _optional_text(
        draft.valuation_config, field="valuation_config", label="估价配置"
    )
    bidding_model_id: str | None = _optional_text(
        draft.bidding_model_id, field="bidding_model_id", label="出价模型"
    )

    deal_price: IntRange | None = _build_int_range(
        draft.deal_price_min,
        draft.deal_price_max,
        field="deal_price",
        label="成交价范围",
        item_label="成交价",
        allow_negative=False,
    )
    actual_value: IntRange | None = _build_int_range(
        draft.actual_value_min,
        draft.actual_value_max,
        field="actual_value",
        label="实际价值范围",
        item_label="实际价值",
        allow_negative=False,
    )
    profit_loss: IntRange | None = _build_int_range(
        draft.profit_loss_min,
        draft.profit_loss_max,
        field="profit_loss",
        label="收益范围",
        item_label="收益",
        allow_negative=True,
    )

    return GameFilter(
        started_from=started_from_utc,
        started_to=started_to_utc,
        finished_from=finished_from_utc,
        finished_to=finished_to_utc,
        venue=venue,
        assistant=assistant,
        box=box,
        buff=buff,
        valuation_model_id=valuation_model_id,
        valuation_config=valuation_config,
        bidding_model_id=bidding_model_id,
        outcome=outcome,
        deal_price=deal_price,
        actual_value=actual_value,
        profit_loss=profit_loss,
    )


class HistoryService:
    """只读历史查询服务：筛选构建、分页、详情、藏品统计与藏品名称映射。

    - 不吞存储层异常：``list_games`` / ``get_game`` / ``item_occurrences`` 抛出的
      异常（如 ``StorageError`` / ``StorageDataError``）原样向上抛，由 UI 显示错误；
    - 只读：只调用 ``list_games`` / ``get_game`` / ``item_occurrences``，不需要也不
      调用任何写接口；不要求存储实现 ``count_games``（总数取 ``GamePage.total``）；
    - ``local_tz`` 为 ``None`` 时按 :func:`resolve_local_timezone` 解析一次并固定，
      同一次页面会话内筛选与展示口径一致。
    """

    _store: HistoryReader
    _catalog: JsonCatalog
    _local_tz: tzinfo
    _items_by_id: dict[int, CatalogItem]

    def __init__(
        self,
        store: HistoryReader,
        catalog: JsonCatalog,
        *,
        local_tz: tzinfo | None = None,
    ) -> None:
        if not isinstance(catalog, JsonCatalog):
            raise TypeError("catalog 必须是 JsonCatalog")
        self._store = store
        self._catalog = catalog
        self._local_tz = resolve_local_timezone(local_tz)
        self._items_by_id = {item.item_id: item for item in catalog.items}

    @property
    def catalog(self) -> JsonCatalog:
        """只读图鉴（供详情渲染使用，不用于猜测历史参数）。"""
        return self._catalog

    @property
    def local_tz(self) -> tzinfo:
        """本服务固定的本地时区口径。"""
        return self._local_tz

    def build_game_filter(
        self,
        draft: HistoryFilterDraft,
        *,
        local_tz: tzinfo | None = None,
    ) -> GameFilter:
        """按本服务时区（或显式 ``local_tz``）构建 ``GameFilter``。"""
        zone: tzinfo = self._local_tz if local_tz is None else local_tz
        return build_game_filter(draft, local_tz=zone)

    def list_page(
        self, query: GameFilter, *, page_index: int, page_size: int
    ) -> GamePage:
        """查询一页（0 起的页码，每页条数 1..``MAX_PAGE_SIZE``）；异常向上抛。"""
        if not isinstance(query, GameFilter):
            raise ValueError("query 必须是 GameFilter")
        if (
            not isinstance(page_index, int)
            or isinstance(page_index, bool)
            or page_index < 0
        ):
            raise ValueError("page_index 必须是非负 int")
        if (
            not isinstance(page_size, int)
            or isinstance(page_size, bool)
            or not 1 <= page_size <= MAX_PAGE_SIZE
        ):
            raise ValueError(f"page_size 必须在 1..{MAX_PAGE_SIZE}")
        offset: int = page_index * page_size
        if offset > MAX_SQLITE_INT:
            raise ValueError("page_index × page_size 超出 SQLite signed 64-bit 范围")
        return self._store.list_games(query, limit=page_size, offset=offset)

    def item_occurrences(
        self, query: GameFilter | None = None
    ) -> tuple[ItemOccurrence, ...]:
        """按筛选统计真值藏品；``None`` 视作 ``GameFilter()``（全部）。"""
        effective: GameFilter = GameFilter() if query is None else query
        if not isinstance(effective, GameFilter):
            raise ValueError("query 必须是 GameFilter 或 None")
        return self._store.item_occurrences(effective)

    def query_page(
        self, query: GameFilter, *, page_index: int, page_size: int
    ) -> HistoryPageResult:
        """查询一页及其同筛选的藏品统计。

        先 ``list_games`` 取页（``page.total`` 为总数），再用**同一个**
        ``GameFilter`` 调 ``item_occurrences``；两者各自是一次只读快照，极端并发
        写入时藏品统计与列表总数可能相差一局。任何异常都不被吞掉。
        """
        page: GamePage = self.list_page(
            query, page_index=page_index, page_size=page_size
        )
        occurrences: tuple[ItemOccurrence, ...] = self.item_occurrences(query)
        return HistoryPageResult(filter=query, page=page, occurrences=occurrences)

    def query(
        self,
        draft: HistoryFilterDraft,
        *,
        page_index: int,
        page_size: int,
        local_tz: tzinfo | None = None,
    ) -> HistoryPageResult:
        """构建筛选并查询一页（便捷组合；校验失败抛 ``HistoryFilterError``）。"""
        query: GameFilter = self.build_game_filter(draft, local_tz=local_tz)
        return self.query_page(query, page_index=page_index, page_size=page_size)

    def get_game(self, game_id: str) -> GameRecord | None:
        """读取完整详情；不存在返回 ``None``，存储/坏数据异常向上抛。"""
        if not isinstance(game_id, str) or not game_id:
            raise ValueError("game_id 必须是非空 str")
        return self._store.get_game(game_id)

    def item_name(self, item_id: int) -> str:
        """藏品显示名：图鉴已知用图鉴名；0 → “未知藏品”；未知 id → “#id 未知藏品”。"""
        if not isinstance(item_id, int) or isinstance(item_id, bool):
            raise ValueError("item_id 必须是 int")
        if item_id == 0:
            return "未知藏品"
        item: CatalogItem | None = self._items_by_id.get(item_id)
        if item is not None:
            return item.name
        return f"#{item_id} 未知藏品"
