"""P6 对局数据页的纯展示层：中文格式化、列表单元格与对局详情 HTML。

本模块不依赖 Qt；``render_game_detail`` 的输出可直接交给 ``QTextBrowser.setHtml``。
所有记录/图鉴中的文本一律先经 :func:`html.escape`，不执行脚本、不拼接未转义内容。

口径：
- 金额统一为前缀 ``¥`` + 千分位（如 ``¥1,234,567``）；收益带符号（``+¥80,000`` /
  ``-¥200,000``），0 显示 ``¥0``；
- 退出局没有结算：金额列显示 ``—``（U+2014），详情只说明一次
  “已退出，无结算与真值藏品”，不显示 0 成交价 / 0 收益冒充数据；
- 时间按 ``local_tz``（``None`` 取本机本地时区，与 ``app.history`` 同一口径）显示；
  详情使用不带时区后缀的简短本地时间；
- 详情只展示业务摘要、显示名模型配置、关键回合与最终真值藏品；列表与统计不暴露
  后台主键或数据表名。
"""

from __future__ import annotations

import html
import math
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, tzinfo
from decimal import Decimal

from nte_auction.app.history import resolve_local_timezone
from nte_auction.domain.actions import ActionRecord, InputReceipt
from nte_auction.domain.config import ConditionRule, RunConfig, TimingConfig
from nte_auction.domain.decisions import (
    BiddingRecord,
    ConditionEvaluation,
    ExitDecision,
    FinalBidPlan,
    InstrumentDecision,
    ReportSkipReason,
    ReportCheckRecord,
    ValuationRecord,
)
from nte_auction.domain.enums import (
    ActionKind,
    ActionLedgerStatus,
    BidGateRejection,
    ConditionCombinator,
    ConditionKind,
    DispatchStatus,
    ExitDecisionReason,
    ExitStrategy,
    GameEndKind,
    GameResult,
    InstrumentBranch,
    InstrumentPolicyMode,
    InstrumentSkipReason,
    RoundOutcome,
)
from nte_auction.domain.observations import RoundObservation, SettlementObservation
from nte_auction.domain.provenance import RunProvenance
from nte_auction.domain.records import GameRecord, RoundRecord
from nte_auction.models.bidding import BiddingIntent, BudgetRule, Player
from nte_auction.models.catalog import (
    UNKNOWN_ITEM_ID,
    UNKNOWN_VALUE,
    CatalogItem,
    JsonCatalog,
)
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.geometry import GridPos
from nte_auction.models.snapshot import ModelParameter, ModelSnapshot, ParameterKind
from nte_auction.models.valuation.contracts import (
    CellsAvg,
    GridItem,
    InfoObservation,
    Reliability,
    TierAvg,
    TierCells,
    TierCount,
    TierSetCount,
    TierSum,
    TotalCells,
    TotalCount,
    ValueDistribution,
)
from nte_auction.storage import GameSummary, HistoryOutcome, ItemOccurrence

__all__: list[str] = [
    "GAME_TABLE_HEADERS",
    "MONEY_SYMBOL",
    "OCCURRENCE_TABLE_HEADERS",
    "end_kind_label",
    "format_local_datetime",
    "format_local_datetime_with_offset",
    "format_money",
    "format_model_parameter_value",
    "format_ratio_percent",
    "format_signed_money",
    "game_table_cells",
    "occurrence_table_cells",
    "outcome_label",
    "render_game_detail",
    "render_notice",
    "result_label",
    "short_option_label",
]

MONEY_SYMBOL: str = "¥"
"""全页统一的金额前缀（游戏内货币口径，仅作展示，不做汇率换算）。"""

EMPTY_AMOUNT: str = "—"
"""退出局/缺失金额的统一占位符（U+2014），不是 0。"""

GAME_TABLE_HEADERS: tuple[str, ...] = (
    "完成时间",
    "场地",
    "角色",
    "结果",
    "成交价",
    "实际价值",
    "收益",
    "回合",
    "估价模型 / 配置",
    "出价模型",
)

OCCURRENCE_TABLE_HEADERS: tuple[str, ...] = (
    "藏品",
    "件数",
    "对局数",
)

# ---------------------------------------------------------------------------
# 枚举/标签
# ---------------------------------------------------------------------------

OUTCOME_LABELS: dict[HistoryOutcome, str] = {
    HistoryOutcome.SELF_WON: "我方获胜",
    HistoryOutcome.OTHER_WON: "他人获胜",
    HistoryOutcome.NO_SALE: "流拍",
    HistoryOutcome.EXITED: "退出",
}

RESULT_LABELS: dict[GameResult, str] = {
    GameResult.SELF_WON: "我方获胜",
    GameResult.OTHER_WON: "他人获胜",
    GameResult.NO_SALE: "流拍",
}

END_KIND_LABELS: dict[GameEndKind, str] = {
    GameEndKind.SETTLED: "正常结算",
    GameEndKind.EXITED: "强制退出",
}

ROUND_OUTCOME_LABELS: dict[RoundOutcome, str] = {
    RoundOutcome.BID_CONFIRMED: "出价已确认",
    RoundOutcome.EXITED: "已退出",
}

EXIT_STRATEGY_LABELS: dict[ExitStrategy, str] = {
    ExitStrategy.NEVER: "始终不退出",
    ExitStrategy.MODEL_SUGGESTION: "按模型建议退出",
    ExitStrategy.THRESHOLD_PER_ROUND: "按回合阈值退出",
}

EXIT_REASON_LABELS: dict[ExitDecisionReason, str] = {
    ExitDecisionReason.POLICY_NEVER: "策略为始终不退出",
    ExitDecisionReason.MODEL_SUGGESTED: "模型建议退出",
    ExitDecisionReason.MODEL_DECLINED: "模型不建议退出",
    ExitDecisionReason.THRESHOLD_TRIGGERED: "系统估价低于阈值",
    ExitDecisionReason.THRESHOLD_NOT_MET: "系统估价未低于阈值",
    ExitDecisionReason.THRESHOLD_DISABLED: "该回合阈值为 0（未启用）",
    ExitDecisionReason.ESTIMATE_UNKNOWN: "系统估价未读到",
}

CONDITION_KIND_LABELS: dict[ConditionKind, str] = {
    ConditionKind.SHAPE_EXISTS: "存在轮廓",
    ConditionKind.QUALITY_EXISTS: "存在品质",
    ConditionKind.BOX_IS: "箱子为",
    ConditionKind.BUFF_IS: "场地 buff 为",
    ConditionKind.SYSTEM_ESTIMATE_ABOVE: "系统估价高于",
    ConditionKind.TOTAL_CELLS_ABOVE: "总格数高于",
}

CONDITION_COMBINATOR_LABELS: dict[ConditionCombinator, str] = {
    ConditionCombinator.ALL: "全部满足（且）",
    ConditionCombinator.ANY: "任一满足（或）",
}

INSTRUMENT_POLICY_MODE_LABELS: dict[InstrumentPolicyMode, str] = {
    InstrumentPolicyMode.NONE: "不使用道具",
    InstrumentPolicyMode.DIRECT: "直接使用",
    InstrumentPolicyMode.CONDITIONAL: "条件使用",
}

INSTRUMENT_BRANCH_LABELS: dict[InstrumentBranch, str] = {
    InstrumentBranch.NONE: "无分支",
    InstrumentBranch.PRIMARY: "主选",
    InstrumentBranch.FALLBACK: "候补",
}

INSTRUMENT_SKIP_REASON_LABELS: dict[InstrumentSkipReason, str] = {
    InstrumentSkipReason.POLICY_DISABLED: "策略未启用（不使用道具）",
    InstrumentSkipReason.ROUND_SIX_FORBIDDEN: "第 6 回合禁止使用道具",
    InstrumentSkipReason.PRIMARY_EXHAUSTED: "主选道具本局已用尽",
    InstrumentSkipReason.FALLBACK_EXHAUSTED: "候补道具本局已用尽",
    InstrumentSkipReason.INSUFFICIENT_TIME: "剩余时间不足",
    InstrumentSkipReason.NOT_SENT: "未发送",
}

BID_GATE_REJECTION_LABELS: dict[BidGateRejection, str] = {
    BidGateRejection.STALE_ROUND: "回合已变化",
    BidGateRejection.ALREADY_ATTEMPTED: "本回合已尝试过出价",
    BidGateRejection.INVALID_ORIGINAL_BID: "原始出价非法",
    BidGateRejection.NO_ASSETS: "资产不足",
    BidGateRejection.INSUFFICIENT_TIME: "剩余时间不足",
}

DISPATCH_STATUS_LABELS: dict[DispatchStatus, str] = {
    DispatchStatus.NOT_SENT: "未发送",
    DispatchStatus.SENT: "已发送",
    DispatchStatus.UNCERTAIN: "不确定是否发送",
}

ACTION_LEDGER_STATUS_LABELS: dict[ActionLedgerStatus, str] = {
    ActionLedgerStatus.PLANNED: "已计划",
    ActionLedgerStatus.SENT: "已发送",
    ActionLedgerStatus.CONFIRMED: "已确认",
    ActionLedgerStatus.FAILED: "失败",
    ActionLedgerStatus.UNCERTAIN: "不确定",
    ActionLedgerStatus.RESOLVED_BY_USER: "用户已处理",
}

ACTION_KIND_LABELS: dict[ActionKind, str] = {
    ActionKind.OPEN_AUCTION_HOME: "打开拍卖主页",
    ActionKind.SELECT_VENUE: "选择场地",
    ActionKind.SELECT_INSTRUMENT_GROUP: "选择仪器组",
    ActionKind.REFILL_INSTRUMENTS: "补充道具",
    ActionKind.START_GAME: "开始对局",
    ActionKind.USE_INSTRUMENT: "使用道具",
    ActionKind.OPEN_REPORT: "打开举报页",
    ActionKind.CLOSE_REPORT: "关闭举报页",
    ActionKind.OPEN_EXIT_CONFIRM: "打开退出确认",
    ActionKind.CONFIRM_EXIT: "确认退出",
    ActionKind.CLEAR_BID_AMOUNT: "清空出价金额",
    ActionKind.ENTER_BID_AMOUNT: "输入出价金额",
    ActionKind.SUBMIT_BID: "提交出价",
    ActionKind.SCROLL_GRID: "滚动网格",
    ActionKind.OPEN_INSTRUMENT_PANEL: "打开仪器组弹层（只读核对）",
    ActionKind.PREVIEW_INSTRUMENT_GROUP: "预览当前仪器组（只读核对，不装备/不购买）",
    ActionKind.SCROLL_INSTRUMENT_PANEL: "滚动仪器组弹层（只读核对）",
    ActionKind.CLOSE_INSTRUMENT_PANEL: "关闭仪器组弹层（只读核对）",
    ActionKind.SKIP_SETTLEMENT_ANIMATION: "跳过结算动画",
    ActionKind.LEAVE_SETTLEMENT: "离开结算页",
}

BIDDING_INTENT_LABELS: dict[BiddingIntent, str] = {
    BiddingIntent.WIN: "竞得",
    BiddingIntent.STICK: "坚持",
    BiddingIntent.DECOY: "诱饵",
    BiddingIntent.WAIT: "观望",
    BiddingIntent.ESTIMATE_RATIO: "按估价比例",
    BiddingIntent.FALLBACK: "保底",
}

RELIABILITY_LABELS: dict[Reliability, str] = {
    Reliability.OK: "可靠",
    Reliability.DEGRADED: "降级",
    Reliability.CONTRADICTORY: "矛盾",
    Reliability.NOT_IMPLEMENTED: "未实现",
}

REPORT_SKIP_REASON_LABELS: dict[ReportSkipReason, str] = {
    ReportSkipReason.DISABLED: "举报检查未启用",
    ReportSkipReason.INSUFFICIENT_TIME: "剩余时间不足",
    ReportSkipReason.NOT_SENT: "未发送",
    ReportSkipReason.PAGE_NOT_CONFIRMED: "举报页未确认",
    ReportSkipReason.READ_FAILED: "等级读取失败",
}

PARAMETER_KIND_LABELS: dict[ParameterKind, str] = {
    ParameterKind.INT: "整数",
    ParameterKind.FLOAT: "浮点",
    ParameterKind.BOOL: "布尔",
    ParameterKind.STRING: "字符串",
    ParameterKind.INT_TUPLE: "整数元组",
    ParameterKind.FLOAT_TUPLE: "浮点元组",
}

# ---------------------------------------------------------------------------
# 基础格式化
# ---------------------------------------------------------------------------


def _ensure_int(value: int, name: str) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"{name} 必须是 int")


def format_money(value: int) -> str:
    """金额（``¥`` + 千分位）；负数为 ``-¥1,000``。收益请用 :func:`format_signed_money`。"""
    _ensure_int(value, "format_money 的 value")
    if value < 0:
        return f"-{MONEY_SYMBOL}{-value:,}"
    return f"{MONEY_SYMBOL}{value:,}"


def format_signed_money(value: int) -> str:
    """带符号金额：正数 ``+¥80,000``、负数 ``-¥200,000``、0 为 ``¥0``。"""
    _ensure_int(value, "format_signed_money 的 value")
    if value > 0:
        return f"+{MONEY_SYMBOL}{value:,}"
    if value < 0:
        return f"-{MONEY_SYMBOL}{-value:,}"
    return f"{MONEY_SYMBOL}0"


def format_ratio_percent(ratio: float) -> str:
    """预算修正系数（小数比例）→ 百分数文本，如 ``0.125`` → ``+12.5%``；0 → ``0%``。"""
    if not isinstance(ratio, float) or not math.isfinite(ratio):
        raise TypeError("format_ratio_percent 的 ratio 必须是有限 float")
    percent: Decimal = Decimal(str(ratio)) * Decimal(100)
    if percent == 0:
        return "0%"
    sign: str = "+" if percent > 0 else "-"
    magnitude: str = format(abs(percent).normalize(), "f")
    return f"{sign}{magnitude}%"


def _utc_offset_text(value: datetime) -> str:
    offset: timedelta | None = value.utcoffset()
    if offset is None:
        return "UTC 偏移未知"
    total_minutes: int = int(offset.total_seconds() // 60)
    sign: str = "+" if total_minutes >= 0 else "-"
    minutes: int = abs(total_minutes)
    hours: int = minutes // 60
    rest: int = minutes % 60
    return f"UTC{sign}{hours:02d}:{rest:02d}"


def format_local_datetime(value: datetime, local_tz: tzinfo | None = None) -> str:
    """把 aware 时间转成本地时间文本 ``YYYY-MM-DD HH:MM:SS``（不带时区后缀）。"""
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("format_local_datetime 需要带时区的 datetime")
    zone: tzinfo = resolve_local_timezone(local_tz)
    local_value: datetime = value.astimezone(zone)
    return local_value.strftime("%Y-%m-%d %H:%M:%S")


def format_local_datetime_with_offset(
    value: datetime, local_tz: tzinfo | None = None
) -> str:
    """本地时间文本 + UTC 偏移，如 ``2026-12-20 12:05:30（UTC+08:00）``。"""
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("format_local_datetime_with_offset 需要带时区的 datetime")
    zone: tzinfo = resolve_local_timezone(local_tz)
    local_value: datetime = value.astimezone(zone)
    return (
        f"{local_value.strftime('%Y-%m-%d %H:%M:%S')}"
        f"（{_utc_offset_text(local_value)}）"
    )


def outcome_label(outcome: HistoryOutcome) -> str:
    """历史结果中文标签：我方获胜 / 他人获胜 / 流拍 / 退出。"""
    if not isinstance(outcome, HistoryOutcome):
        raise TypeError("outcome_label 需要 HistoryOutcome")
    return OUTCOME_LABELS[outcome]


def result_label(result: GameResult | None) -> str:
    """正常结算结果标签；``None``（退出局）为“退出（无结算）”。"""
    if result is None:
        return "退出（无结算）"
    if not isinstance(result, GameResult):
        raise TypeError("result_label 需要 GameResult 或 None")
    return RESULT_LABELS[result]


def end_kind_label(end_kind: GameEndKind) -> str:
    """整局结束方式标签。"""
    if not isinstance(end_kind, GameEndKind):
        raise TypeError("end_kind_label 需要 GameEndKind")
    return END_KIND_LABELS[end_kind]


def short_option_label(label: str) -> str:
    """列表用的简短选项标签：去掉括号里的技术 ID。

    例如 ``"单格均价（single_cell_average）"`` → ``"单格均价"``、
    ``"标准型（standard）"`` → ``"标准型"``；不含括号的标签原样返回。
    只用于表格单元格（空间有限）；下拉框与详情仍显示完整信息。
    若去掉括号后为空（如标签本身以括号开头），返回原标签。
    """
    if not isinstance(label, str):
        raise TypeError("short_option_label 需要 str")
    for separator in ("（", "("):
        if separator in label:
            head: str = label.split(separator, 1)[0].strip()
            if head:
                return head
            return label
    return label


def parameter_kind_label(kind: ParameterKind) -> str:
    """模型参数类型中文标签。"""
    if not isinstance(kind, ParameterKind):
        raise TypeError("parameter_kind_label 需要 ParameterKind")
    return f"{PARAMETER_KIND_LABELS[kind]}（{kind.value}）"


def format_model_parameter_value(parameter: ModelParameter) -> str:
    """模型参数“值”的展示文本（精确、确定性，不做四舍五入或摘要）。"""
    if not isinstance(parameter, ModelParameter):
        raise TypeError("format_model_parameter_value 需要 ModelParameter")
    kind: ParameterKind = parameter.kind
    if kind is ParameterKind.INT:
        return str(parameter.int_value)
    if kind is ParameterKind.FLOAT:
        return repr(parameter.float_value)
    if kind is ParameterKind.BOOL:
        return "true" if parameter.bool_value else "false"
    if kind is ParameterKind.STRING:
        if parameter.string_value == "":
            return "（空字符串）"
        return parameter.string_value
    if kind is ParameterKind.INT_TUPLE:
        if not parameter.int_values:
            return "()"
        return "(" + ", ".join(str(value) for value in parameter.int_values) + ")"
    if kind is ParameterKind.FLOAT_TUPLE:
        if not parameter.float_values:
            return "()"
        return "(" + ", ".join(repr(value) for value in parameter.float_values) + ")"
    return f"（未知参数类型：{kind.value}）"


# ---------------------------------------------------------------------------
# 列表单元格
# ---------------------------------------------------------------------------


def game_table_cells(
    summary: GameSummary,
    *,
    local_tz: tzinfo | None = None,
    valuation_model_label: str | None = None,
    valuation_config_label: str | None = None,
    bidding_model_label: str | None = None,
) -> tuple[str, ...]:
    """一条 ``GameSummary`` → “对局数据”表格的一行（列序同 ``GAME_TABLE_HEADERS``）。

    退出局（``settlement is None``）的成交价/实际价值/收益为 ``—``，不显示 0。
    模型显示名可由调用方按模型目录选项传入；省略时用存储的稳定 ID。
    """

    valuation_text: str = (
        valuation_model_label if valuation_model_label is not None else summary.valuation_model_id
    )
    config_text: str = (
        valuation_config_label if valuation_config_label is not None else summary.valuation_config
    )
    bidding_text: str = (
        bidding_model_label if bidding_model_label is not None else summary.bidding_model_id
    )
    settlement: SettlementObservation | None = None
    deal_text: str = EMPTY_AMOUNT
    actual_text: str = EMPTY_AMOUNT
    profit_text: str = EMPTY_AMOUNT
    if summary.settlement is not None:
        deal_text = format_money(summary.settlement.deal_price)
        actual_text = format_money(summary.settlement.actual_value)
        profit_text = format_signed_money(summary.settlement.profit_loss)
    return (
        format_local_datetime(summary.finished_at, local_tz),
        summary.venue.value,
        summary.assistant.value,
        outcome_label(summary.outcome),
        deal_text,
        actual_text,
        profit_text,
        str(summary.round_count),
        f"{valuation_text} / {config_text}",
        bidding_text,
    )


def occurrence_table_cells(
    occurrence: ItemOccurrence, *, item_name: str | None = None
) -> tuple[str, ...]:
    """一条真值藏品统计 → 表格一行（列序同 ``OCCURRENCE_TABLE_HEADERS``）。

    ``item_name`` 通常来自 ``HistoryService.item_name``；缺省按未知藏品兜底显示。
    """
    name_text: str = (
        item_name if item_name is not None else f"#{occurrence.item_id} 未知藏品"
    )
    return (
        name_text,
        str(occurrence.occurrence_count),
        str(occurrence.game_count),
    )


# ---------------------------------------------------------------------------
# HTML 基础构件（所有动态文本必须经 _esc）
# ---------------------------------------------------------------------------

_H1_STYLE: str = "color:#15324f; font-size:15pt; margin-bottom:2px;"
_H2_STYLE: str = "color:#15324f; font-size:11.5pt; margin-top:10px; margin-bottom:3px;"
_H3_STYLE: str = "color:#244a6b; font-size:11.5pt; margin-top:14px; margin-bottom:4px;"
_H4_STYLE: str = "color:#244a6b; font-size:10.5pt; margin-top:10px; margin-bottom:3px;"
_MUTED_STYLE: str = "color:#5b6b7c;"
_WARN_STYLE: str = "color:#b42318;"
_TH_BG: str = "#e8eef5"
_KV_BG: str = "#f4f7fa"

_OUTCOME_COLORS: dict[HistoryOutcome, str] = {
    HistoryOutcome.SELF_WON: "#1a7f37",
    HistoryOutcome.OTHER_WON: "#475467",
    HistoryOutcome.NO_SALE: "#b54708",
    HistoryOutcome.EXITED: "#b42318",
}


def _esc(value: str) -> str:
    return html.escape(value, quote=True)


def _bool_text(value: bool) -> str:
    return "是" if value else "否"


def _bilingual(label: str, raw: str) -> str:
    return f"{_esc(label)}（{_esc(raw)}）"


def _h2(text: str) -> str:
    return f'<h2 style="{_H2_STYLE}">{_esc(text)}</h2>'


def _h3(text: str) -> str:
    return f'<h3 style="{_H3_STYLE}">{_esc(text)}</h3>'


def _h4(text: str) -> str:
    return f'<h4 style="{_H4_STYLE}">{_esc(text)}</h4>'


def _caption(text: str) -> str:
    return f'<p style="margin-top:10px; margin-bottom:3px;"><b>{_esc(text)}</b></p>'


def _note(text: str) -> str:
    return f'<p style="{_MUTED_STYLE}">{_esc(text)}</p>'


def _warn(text: str) -> str:
    return f'<p style="{_WARN_STYLE}">{_esc(text)}</p>'


def _badge(text: str, bgcolor: str) -> str:
    return (
        f'<span style="background-color:{bgcolor}; color:#ffffff; font-weight:bold;">'
        f"&nbsp;{_esc(text)}&nbsp;</span>"
    )


def _outcome_badge(outcome: HistoryOutcome) -> str:
    if outcome is HistoryOutcome.EXITED:
        return _badge("退出（无结算、无真值）", _OUTCOME_COLORS[outcome])
    return _badge(OUTCOME_LABELS[outcome], _OUTCOME_COLORS[outcome])


def _kv_table(rows: Sequence[tuple[str, str]]) -> str:
    """两列表格；``value`` 必须是已转义的安全 HTML。"""
    parts: list[str] = [
        '<table border="1" cellspacing="0" cellpadding="5" width="100%">'
    ]
    for label, value_html in rows:
        parts.append(
            f'<tr><th align="left" valign="top" width="26%" bgcolor="{_KV_BG}">'
            f"{_esc(label)}</th>"
            f'<td valign="top">{value_html}</td></tr>'
        )
    parts.append("</table>")
    return "".join(parts)


def _data_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> str:
    """数据表格；``rows`` 的每个单元格都必须是已转义的安全 HTML。"""
    parts: list[str] = [
        f'<table border="1" cellspacing="0" cellpadding="4" width="100%">'
    ]
    header_cells: list[str] = []
    for header in headers:
        header_cells.append(
            f'<th align="left" valign="top" bgcolor="{_TH_BG}">{_esc(header)}</th>'
        )
    parts.append("<tr>" + "".join(header_cells) + "</tr>")
    for row in rows:
        cells: list[str] = []
        for cell in row:
            cells.append(f'<td valign="top">{cell}</td>')
        parts.append("<tr>" + "".join(cells) + "</tr>")
    parts.append("</table>")
    return "".join(parts)


# ---------------------------------------------------------------------------
# 图文片段：图鉴 / 网格 / 情报 / 玩家
# ---------------------------------------------------------------------------


def _catalog_index(catalog: JsonCatalog) -> dict[int, CatalogItem]:
    if not isinstance(catalog, JsonCatalog):
        raise TypeError("catalog 必须是 JsonCatalog")
    return {item.item_id: item for item in catalog.items}


def _catalog_plain_name(item_id: int, catalog_index: Mapping[int, CatalogItem]) -> str:
    """图鉴名称（纯文本，不带 #id）：已知用图鉴名；未知不猜测。"""
    if item_id == UNKNOWN_ITEM_ID:
        return "未知藏品"
    item: CatalogItem | None = catalog_index.get(item_id)
    if item is None:
        return f"#{item_id} 未知藏品"
    return item.name


def _item_label(item_id: int, catalog_index: Mapping[int, CatalogItem]) -> str:
    """网格藏品名（纯文本）：已知 ``名称（#id）``；未知 ``#id 未知藏品``。"""
    if item_id == UNKNOWN_ITEM_ID:
        return "未知藏品（#0）"
    item: CatalogItem | None = catalog_index.get(item_id)
    if item is None:
        return f"#{item_id} 未知藏品"
    return f"{item.name}（#{item_id}）"


_GRID_HEADERS: tuple[str, ...] = (
    "序号",
    "坐标",
    "轮廓",
    "藏品",
    "价值",
    "品质",
    "类型",
)


def _grid_position_text(item: GridItem) -> str:
    pos: GridPos | None = item.pos
    if pos is not None:
        return f"行 {pos.row}，列 {pos.col}"
    display: GridPos | None = item.display
    if display is not None:
        return f"展示格：行 {display.row}，列 {display.col}（轮廓未知）"
    return EMPTY_AMOUNT


def _grid_row(
    item: GridItem, index: int, catalog_index: Mapping[int, CatalogItem]
) -> tuple[str, ...]:
    shape_text: str = (
        "未知" if item.shape is None else f"{item.shape.rows}×{item.shape.cols}"
    )
    value_text: str = "未知" if item.value == UNKNOWN_VALUE else format_money(item.value)
    return (
        str(index),
        _esc(_grid_position_text(item)),
        _esc(shape_text),
        _esc(_item_label(item.item_id, catalog_index)),
        _esc(value_text),
        _esc(item.quality.value),
        _esc(item.item_type.value),
    )


def _render_grid(
    items: tuple[GridItem, ...],
    catalog_index: Mapping[int, CatalogItem],
    *,
    empty_text: str,
) -> str:
    if not items:
        return _note(empty_text)
    rows: list[tuple[str, ...]] = []
    for index, item in enumerate(items, start=1):
        rows.append(_grid_row(item, index, catalog_index))
    return _data_table(_GRID_HEADERS, rows)


def _info_text(info: InfoObservation) -> tuple[str, str, bool]:
    """把具体情报类型（显式 isinstance）转成 (类型名, 内容摘要, 是否公开)。"""
    if isinstance(info, TotalCount):
        return ("藏品总数（TotalCount）", f"总件数：{info.n}", info.is_public)
    if isinstance(info, TierCount):
        return (
            "品质件数（TierCount）",
            f"{info.quality.value} 品质：{info.n} 件",
            info.is_public,
        )
    if isinstance(info, TierSetCount):
        names: str = "、".join(quality.value for quality in info.qualities)
        return (
            "品质集合件数（TierSetCount）",
            f"{names} 组合：{info.n} 件",
            info.is_public,
        )
    if isinstance(info, TotalCells):
        return ("总格数（TotalCells）", f"共 {info.n} 格", info.is_public)
    if isinstance(info, TierCells):
        return (
            "品质格数（TierCells）",
            f"{info.quality.value} 品质：{info.n} 格",
            info.is_public,
        )
    if isinstance(info, TierSum):
        return (
            "品质价值总和（TierSum）",
            f"{info.quality.value} 品质：{format_money(info.value)}",
            info.is_public,
        )
    if isinstance(info, TierAvg):
        return (
            "品质平均价值（TierAvg）",
            f"{info.quality.value} 品质：{format_money(info.value)}",
            info.is_public,
        )
    if isinstance(info, CellsAvg):
        return (
            "每格平均价值（CellsAvg）",
            f"每 {info.cells} 格：{format_money(info.value)}",
            info.is_public,
        )
    return (
        "未识别的情报类型",
        f"未知 InfoObservation 子类：{type(info).__name__}",
        info.is_public,
    )


def _render_infos(infos: tuple[InfoObservation, ...]) -> str:
    if not infos:
        return _note("无情报记录（infos 为空）。")
    rows: list[tuple[str, ...]] = []
    for info in infos:
        kind_text, summary, is_public = _info_text(info)
        rows.append(
            (
                _esc(kind_text),
                _esc(summary),
                _esc("公开" if is_public else "非公开"),
            )
        )
    return _data_table(("情报类型", "内容", "是否公开"), rows)


def _format_slots(values: tuple[int, ...], *, money: bool) -> str:
    parts: list[str] = []
    for index, value in enumerate(values, start=1):
        amount: str = f"{value:,}" if money else str(value)
        parts.append(f"R{index}={amount}")
    return " ".join(parts)


def _render_players(snapshot: RoundObservation) -> str:
    dark: bool = snapshot.buff is FieldBuff.DARK
    headers: tuple[str, ...] = (
        "位置",
        "名称",
        "角色",
        "是否本人",
        "已退出",
        "出价历史（R1→R6）",
        "道具历史（R1→R6）",
    )
    rows: list[tuple[str, ...]] = []
    for index, player in enumerate(snapshot.players, start=1):
        rows.append(
            (
                _esc(str(index)),
                _esc(player.name),
                _esc(player.assistant.value),
                _esc(_bool_text(player.is_myself)),
                _esc(_bool_text(player.has_exited)),
                _esc(_format_slots(player.bidding_history, money=not dark)),
                _esc(_format_slots(player.instrument_history, money=False)),
            )
        )
    parts: list[str] = [_data_table(headers, rows)]
    if dark:
        parts.append(
            _note(
                "本回合场地 buff 为“天黑了”：对手出价历史存的是名次（0..4，可并列），"
                "不是金额；本人实际出价金额见最终出价计划与动作。"
            )
        )
    parts.append(
        _note(
            "玩家数据为采集到的每回合累计快照原样（出价/道具各 6 槽，R1→R6；0 为占位或"
            "已退出），不是补造的逐回合权威矩阵；最后一回合的对手出价没有下一快照，"
            "历史库不保存也不猜测，DARK 对手金额同样不可得。"
        )
    )
    parts.append(
        _note(
            "道具历史（instrument_history）当前仅保存原始占位值，0 不能解读为"
            "“确认未使用”；used_instrument 为 None 表示未观测，不等同于未使用。"
        )
    )
    return "".join(parts)


# ---------------------------------------------------------------------------
# 图文片段：条件、动作
# ---------------------------------------------------------------------------


def _describe_condition(rule: ConditionRule) -> str:
    """一条条件配置的纯文本摘要（不转义；调用方负责 escape）。"""
    kind: ConditionKind = rule.kind
    if kind is ConditionKind.SHAPE_EXISTS:
        if rule.shapes:
            shapes: str = "、".join(
                f"{shape.rows}×{shape.cols}" for shape in rule.shapes
            )
            return f"存在轮廓：{shapes}"
        return "存在轮廓：未限制"
    if kind is ConditionKind.QUALITY_EXISTS:
        if rule.qualities:
            qualities: str = "、".join(quality.value for quality in rule.qualities)
            return f"存在品质：{qualities}"
        return "存在品质：未限制"
    if kind is ConditionKind.BOX_IS:
        return f"箱子为：{rule.box.value}" if rule.box is not None else "箱子：未限制"
    if kind is ConditionKind.BUFF_IS:
        return (
            f"场地 buff 为：{rule.buff.value}"
            if rule.buff is not None
            else "场地 buff：未限制"
        )
    if kind is ConditionKind.SYSTEM_ESTIMATE_ABOVE:
        if rule.threshold == 0:
            return "系统估价：未限制"
        return f"系统估价 > {format_money(rule.threshold)}"
    if kind is ConditionKind.TOTAL_CELLS_ABOVE:
        if rule.threshold == 0:
            return "总格数：未限制"
        return f"总格数 > {rule.threshold}"
    return f"未知条件类型：{kind.value}"


def _render_round_policies(config: RunConfig) -> str:
    headers: tuple[str, ...] = (
        "回合",
        "模式",
        "主选顺序",
        "候补顺序",
        "条件组合",
        "条件（至多 3 条）",
    )
    rows: list[tuple[str, ...]] = []
    for index, policy in enumerate(config.round_instrument_policies, start=1):
        primary_parts: list[str] = []
        for instrument in policy.primary_order:
            primary_parts.append(_esc(instrument.value))
        primary_text: str = " → ".join(primary_parts) if primary_parts else "无"
        fallback_parts: list[str] = []
        for instrument in policy.fallback_order:
            fallback_parts.append(_esc(instrument.value))
        fallback_text: str = " → ".join(fallback_parts) if fallback_parts else "无"
        mode_text: str = _bilingual(
            INSTRUMENT_POLICY_MODE_LABELS[policy.mode], policy.mode.value
        )
        if policy.mode is InstrumentPolicyMode.CONDITIONAL:
            combinator_text: str = _bilingual(
                CONDITION_COMBINATOR_LABELS[policy.combinator],
                policy.combinator.value,
            )
            if policy.conditions:
                condition_lines: list[str] = []
                for condition_index, rule in enumerate(policy.conditions, start=1):
                    state_text: str = "启用" if rule.enabled else "未启用"
                    condition_lines.append(
                        f"规则 {condition_index}［{state_text}］"
                        f"{_esc(_describe_condition(rule))}"
                    )
                conditions_text: str = "<br>".join(condition_lines)
            else:
                conditions_text = _esc("无条件（不满足时走候补/不使用）")
        else:
            combinator_text = EMPTY_AMOUNT
            conditions_text = EMPTY_AMOUNT
        rows.append(
            (
                f"R{index}",
                mode_text,
                primary_text,
                fallback_text,
                combinator_text,
                conditions_text,
            )
        )
    return _data_table(headers, rows)


def _render_condition_evaluation(evaluation: ConditionEvaluation) -> str:
    previous_text: str = (
        f"{evaluation.previous_round}（无上一回合）"
        if evaluation.previous_round == 0
        else str(evaluation.previous_round)
    )
    summary_rows: list[tuple[str, str]] = [
        ("评估回合（round_no）", _esc(str(evaluation.round_no))),
        ("参考上一回合（previous_round）", _esc(previous_text)),
        (
            "组合方式（combinator）",
            _bilingual(
                CONDITION_COMBINATOR_LABELS[evaluation.combinator],
                evaluation.combinator.value,
            ),
        ),
        ("整体是否满足（satisfied）", _esc(_bool_text(evaluation.satisfied))),
        ("上一回合总格数（total_cells）", _esc(str(evaluation.total_cells))),
        (
            "总格数是否精确（total_cells_precise）",
            _esc(_bool_text(evaluation.total_cells_precise)),
        ),
    ]
    parts: list[str] = [_kv_table(summary_rows)]
    if not evaluation.outcomes:
        parts.append(_note("本次评估没有条件行结果（outcomes 为空）。"))
        return "".join(parts)
    outcome_rows: list[tuple[str, ...]] = []
    for outcome in evaluation.outcomes:
        outcome_rows.append(
            (
                _esc(str(outcome.rule_index)),
                _esc(
                    f"{CONDITION_KIND_LABELS[outcome.kind]}（{outcome.kind.value}）"
                ),
                _esc(_bool_text(outcome.enabled)),
                _esc(_bool_text(outcome.satisfied)),
            )
        )
    parts.append(
        _data_table(
            (
                "规则索引（rule_index）",
                "条件类型（kind）",
                "已启用（enabled）",
                "是否满足（satisfied）",
            ),
            outcome_rows,
        )
    )
    parts.append(
        _note(
            "规则索引为配置中的 0 起下标；禁用的条件行不计入组合。条件统一读取上一已完成"
            "回合快照，R1 没有上一回合时为不满足。"
        )
    )
    return "".join(parts)


def _render_action(action: ActionRecord, *, caption: str) -> str:
    receipt: InputReceipt = action.receipt
    error_text: str
    if receipt.error is None:
        error_text = "无"
    elif receipt.error == "":
        error_text = "（空字符串）"
    else:
        error_text = receipt.error
    if action.ledger_status is None:
        ledger_text: str = _esc("无账本记录")
    else:
        ledger_text = _bilingual(
            ACTION_LEDGER_STATUS_LABELS[action.ledger_status],
            action.ledger_status.value,
        )
    rows: list[tuple[str, str]] = [
        (
            "动作类型（ActionKind）",
            _bilingual(ACTION_KIND_LABELS[receipt.action], receipt.action.value),
        ),
        ("attempt_id", _esc(receipt.attempt_id)),
        ("目标（target）", _esc(receipt.target)),
        ("回合（round_no）", _esc(str(receipt.round_no))),
        (
            "发送状态（dispatch_status）",
            _bilingual(
                DISPATCH_STATUS_LABELS[receipt.dispatch_status],
                receipt.dispatch_status.value,
            ),
        ),
        ("发送时刻（sent_at，单调时钟秒）", _esc(f"{receipt.sent_at:.3f} 秒")),
        ("错误（error）", _esc(error_text)),
        ("账本状态（ledger_status）", ledger_text),
        ("效果已确认（effect_confirmed）", _esc(_bool_text(action.effect_confirmed))),
    ]
    return _caption(caption) + _kv_table(rows)


def _render_actions(
    actions: tuple[ActionRecord, ...], *, label: str, empty_text: str
) -> str:
    if not actions:
        return _note(empty_text)
    parts: list[str] = []
    total: int = len(actions)
    for index, action in enumerate(actions, start=1):
        parts.append(_render_action(action, caption=f"{label} {index}/{total}"))
    return "".join(parts)


# ---------------------------------------------------------------------------
# 图文片段：决策记录
# ---------------------------------------------------------------------------


def _render_instrument_decision(decision: InstrumentDecision) -> str:
    chosen_text: str = "无" if decision.chosen is None else decision.chosen.value
    if decision.skip_reason is None:
        skip_text: str = _esc("无")
    else:
        skip_text = _bilingual(
            INSTRUMENT_SKIP_REASON_LABELS[decision.skip_reason],
            decision.skip_reason.value,
        )
    conditions_text: str = (
        "无" if decision.conditions is None else "有（见下方“条件评估”）"
    )
    rows: list[tuple[str, str]] = [
        (
            "策略模式（mode）",
            _bilingual(
                INSTRUMENT_POLICY_MODE_LABELS[decision.mode], decision.mode.value
            ),
        ),
        (
            "命中分支（branch）",
            _bilingual(INSTRUMENT_BRANCH_LABELS[decision.branch], decision.branch.value),
        ),
        ("选用道具（chosen）", _esc(chosen_text)),
        ("跳过原因（skip_reason）", skip_text),
        ("条件评估（conditions）", _esc(conditions_text)),
    ]
    return _kv_table(rows)


def _render_valuation(valuation: ValuationRecord | None) -> str:
    if valuation is None:
        return _note("无估价记录（本回合未进入估价，或为退出回合）。")
    distribution: ValueDistribution = valuation.distribution
    rows: list[tuple[str, str]] = [
        ("点估计价格（price_estimate）", _esc(format_money(valuation.price_estimate))),
        ("分布均值（mean）", _esc(format_money(distribution.mean))),
        ("p10", _esc(format_money(distribution.p10))),
        ("p25", _esc(format_money(distribution.p25))),
        ("p50", _esc(format_money(distribution.p50))),
        ("p75", _esc(format_money(distribution.p75))),
        ("p90", _esc(format_money(distribution.p90))),
        ("点估计方法（point_method）", _esc(valuation.point_method)),
        ("配置名（config_name）", _esc(valuation.config_name)),
        ("已知价值（known_value）", _esc(format_money(valuation.known_value))),
        (
            "未知部分期望价值（unknown_expected_value）",
            _esc(format_money(valuation.unknown_expected_value)),
        ),
        (
            "可靠性（reliability）",
            _bilingual(RELIABILITY_LABELS[valuation.reliability], valuation.reliability.value),
        ),
    ]
    return _kv_table(rows)


def _player_name_at(players: tuple[Player, ...], index: int) -> str:
    if 0 <= index < len(players):
        return players[index].name
    return "（无对应玩家）"


def _render_report_check(
    report: ReportCheckRecord | None, players: tuple[Player, ...]
) -> str:
    if report is None:
        return _note("无举报检查记录（本回合未进入举报检查）。")
    rows: list[tuple[str, str]] = [
        ("是否执行（performed）", _esc(_bool_text(report.performed))),
    ]
    if report.skip_reason is None:
        rows.append(("跳过原因（skip_reason）", _esc("无")))
    else:
        rows.append(
            (
                "跳过原因（skip_reason）",
                _bilingual(
                    REPORT_SKIP_REASON_LABELS[report.skip_reason],
                    report.skip_reason.value,
                ),
            )
        )
    if report.levels:
        level_rows: list[tuple[str, ...]] = []
        for level_observation in report.levels:
            level_text: str = (
                f"{level_observation.level}（已退出）"
                if level_observation.level == 0
                else str(level_observation.level)
            )
            level_rows.append(
                (
                    _esc(str(level_observation.player_index)),
                    _esc(_player_name_at(players, level_observation.player_index)),
                    _esc(level_text),
                )
            )
        rows.append(
            ("等级读数（levels）", _data_table(("玩家索引", "玩家名称", "等级"), level_rows))
        )
    else:
        rows.append(("等级读数（levels）", _esc("无")))
    if report.newly_exited_player_indices:
        exited_parts: list[str] = []
        for index in report.newly_exited_player_indices:
            exited_parts.append(f"{index}（{_player_name_at(players, index)}）")
        exited_text: str = "、".join(exited_parts)
    else:
        exited_text = "无"
    rows.append(
        ("新增退出玩家索引（newly_exited_player_indices）", _esc(exited_text))
    )
    return _kv_table(rows) + _note(
        "等级为 0 表示该玩家已退出；玩家索引 0 起，对应本回合快照的玩家列表顺序。"
    )


def _render_bidding(bidding: BiddingRecord | None) -> str:
    if bidding is None:
        return _note("无出价决策记录（本回合未进入出价）。")
    rows: list[tuple[str, str]] = [
        ("模型建议出价（bid_decision）", _esc(format_money(bidding.bid_decision))),
        ("模型建议退出（suggest_exit）", _esc(_bool_text(bidding.suggest_exit))),
        (
            "出价意图（intent）",
            _bilingual(BIDDING_INTENT_LABELS[bidding.intent], bidding.intent.value),
        ),
    ]
    return _kv_table(rows) + _note(
        "此处是模型原始建议值（bid_decision），不是实际提交额；实际提交以安全门后的"
        "最终出价计划（final_bid_plan）与动作为准。"
    )


def _render_exit_decision(decision: ExitDecision | None) -> str:
    if decision is None:
        return _note("无退出决策记录（本回合未进入退出判定）。")
    estimate_text: str = (
        "未读到（0）"
        if decision.system_estimate == 0
        else format_money(decision.system_estimate)
    )
    threshold_text: str = (
        f"{MONEY_SYMBOL}0（未启用）"
        if decision.threshold == 0
        else format_money(decision.threshold)
    )
    rows: list[tuple[str, str]] = [
        (
            "退出策略（strategy）",
            _bilingual(
                EXIT_STRATEGY_LABELS[decision.strategy], decision.strategy.value
            ),
        ),
        ("模型建议退出（suggest_exit）", _esc(_bool_text(decision.suggest_exit))),
        ("系统估价（system_estimate）", _esc(estimate_text)),
        ("退出阈值（threshold）", _esc(threshold_text)),
        ("请求退出（requested）", _esc(_bool_text(decision.requested))),
        (
            "原因（reason）",
            _bilingual(EXIT_REASON_LABELS[decision.reason], decision.reason.value),
        ),
    ]
    return _kv_table(rows)


def _render_final_bid_plan(
    plan: FinalBidPlan | None,
    bidding: BiddingRecord | None,
    *,
    round_outcome: RoundOutcome,
) -> str:
    if plan is None:
        if round_outcome is RoundOutcome.EXITED:
            extra_text: str = ""
            if bidding is not None:
                extra_text = (
                    f" 模型建议出价（bid_decision）为 {format_money(bidding.bid_decision)}，"
                    "仅作为建议记录，不是实际出价。"
                )
            return _note(
                "无最终出价计划（退出回合不进入最终出价，未生成出价计划）。"
                + extra_text
            )
        return _note("无最终出价计划。")
    final_text: str = (
        format_money(plan.final_bid)
        if plan.allowed
        else f"{MONEY_SYMBOL}0（未允许出价，不会提交）"
    )
    if plan.rejection is None:
        rejection_text: str = _esc("无")
    else:
        rejection_text = _bilingual(
            BID_GATE_REJECTION_LABELS[plan.rejection], plan.rejection.value
        )
    rows: list[tuple[str, str]] = [
        ("原始出价（original_bid）", _esc(format_money(plan.original_bid))),
        ("资产（assets）", _esc(format_money(plan.assets))),
        ("最终出价（final_bid）", _esc(final_text)),
        ("是否允许出价（allowed）", _esc(_bool_text(plan.allowed))),
        (
            "是否因资产上限被截断（clamped_by_assets）",
            _esc(_bool_text(plan.clamped_by_assets)),
        ),
        ("拒绝原因（rejection）", rejection_text),
    ]
    parts: list[str] = [_kv_table(rows)]
    if bidding is not None:
        suggested: int = bidding.bid_decision
        if not plan.allowed:
            compare_text: str = (
                f"模型建议 {format_money(suggested)}，但最终计划不允许出价（未提交）。"
            )
        elif plan.final_bid == suggested:
            compare_text = f"最终出价与模型建议一致：{format_money(suggested)}。"
        else:
            compare_text = (
                f"模型建议 {format_money(suggested)} → 最终出价 "
                f"{format_money(plan.final_bid)}（已调整）。"
            )
        parts.append(_note(compare_text))
    return "".join(parts)


# ---------------------------------------------------------------------------
# 图文片段：配置 / 溯源 / 回合 / 详情
# ---------------------------------------------------------------------------


def _render_config(config: RunConfig, catalog_index: Mapping[int, CatalogItem]) -> str:
    budget: BudgetRule = config.budget_rule
    ratio_text: str = (
        f"{format_ratio_percent(budget.budget_ratio)}"
        f"（budget_ratio={budget.budget_ratio!r}）"
    )
    offset_text: str = (
        f"{MONEY_SYMBOL}0（不调整）"
        if budget.budget_offset == 0
        else format_signed_money(budget.budget_offset)
    )
    rows: list[tuple[str, str]] = [
        ("场地（venue）", _esc(config.venue.value)),
        ("角色（assistant）", _esc(config.assistant.value)),
        ("仪器组（instrument_group）", _esc(config.instrument_group.value)),
        ("估价模型（valuation_model_id）", _esc(config.valuation_model_id)),
        ("估价配置（valuation_config）", _esc(config.valuation_config)),
        ("出价模型（bidding_model_id）", _esc(config.bidding_model_id)),
        (
            "举报检查（report_check_enabled）",
            _esc("开启" if config.report_check_enabled else "关闭"),
        ),
        (
            "最低资产要求（required_min_assets）",
            _esc(
                f"{MONEY_SYMBOL}0（不限制）"
                if config.required_min_assets == 0
                else format_money(config.required_min_assets)
            ),
        ),
        (
            "最大局数（max_games）",
            _esc("0（不限制）" if config.max_games == 0 else str(config.max_games)),
        ),
        ("预算修正系数（budget_ratio）", _esc(ratio_text)),
        ("预算修正值（budget_offset）", _esc(offset_text)),
        (
            "退出策略（exit_strategy）",
            _bilingual(EXIT_STRATEGY_LABELS[config.exit_strategy], config.exit_strategy.value),
        ),
    ]
    parts: list[str] = [_kv_table(rows)]

    adjustments: Mapping[int, int] = budget.special_item_budget_adjustments
    parts.append(
        _caption(
            f"特别关注藏品预算项（special_item_budget_adjustments，共 {len(adjustments)} 项）"
        )
    )
    if adjustments:
        adjustment_rows: list[tuple[str, ...]] = []
        for item_id in sorted(adjustments.keys()):
            adjustment_rows.append(
                (
                    _esc(str(item_id)),
                    _esc(_catalog_plain_name(item_id, catalog_index)),
                    _esc(format_signed_money(adjustments[item_id])),
                )
            )
        parts.append(
            _data_table(
                ("藏品 ID", "藏品名称（当前图鉴对照）", "预算修正值"),
                adjustment_rows,
            )
        )
        parts.append(
            _note(
                "special_item_budget_adjustments 按已确认出现的特别关注藏品逐件累加"
                "（模型口径）；0 表示不修正。名称来自当前图鉴，仅供识别，不是历史快照。"
            )
        )
    else:
        parts.append(_note("无特别关注藏品预算项（special_item_budget_adjustments 为空）。"))

    parts.append(
        _caption(
            "回合退出阈值（round_exit_thresholds）"
            f"：策略为 {EXIT_STRATEGY_LABELS[config.exit_strategy]}"
        )
    )
    threshold_rows: list[tuple[str, ...]] = []
    for index, threshold in enumerate(config.round_exit_thresholds, start=1):
        threshold_text: str = (
            f"{MONEY_SYMBOL}0（未启用）" if threshold == 0 else format_money(threshold)
        )
        threshold_rows.append((f"R{index}", _esc(threshold_text)))
    parts.append(_data_table(("回合", "系统估价阈值"), threshold_rows))
    parts.append(
        _note(
            "阈值为 0 表示该回合不启用“按系统估价阈值退出”；阈值策略下系统估价低于"
            "阈值时请求退出。"
        )
    )

    parts.append(_caption("每回合道具策略（round_instrument_policies）"))
    parts.append(_render_round_policies(config))
    parts.append(
        _note(
            "以上是配置策略，不是实际决策；条件基于上一已完成回合快照，禁用的条件行"
            "不计入组合，阈值 0 表示不设限；第 6 回合由配置校验强制为“不使用道具”。"
        )
    )

    timing: TimingConfig = config.timing
    parts.append(_caption("时序配置（timing）"))
    timing_rows: list[tuple[str, ...]] = [
        ("轮询间隔（poll_interval_seconds）", _esc(f"{timing.poll_interval_seconds!r} 秒")),
        (
            "观测超时（observation_timeout_seconds）",
            _esc(f"{timing.observation_timeout_seconds!r} 秒"),
        ),
        (
            "动作超时（action_timeout_seconds）",
            _esc(f"{timing.action_timeout_seconds!r} 秒"),
        ),
        (
            "结果超时（result_timeout_seconds）",
            _esc(f"{timing.result_timeout_seconds!r} 秒"),
        ),
        (
            "回合时间预算（round_time_budget_seconds）",
            _esc(f"{timing.round_time_budget_seconds!r} 秒"),
        ),
        (
            "出价保留时间（bid_reserve_seconds）",
            _esc(f"{timing.bid_reserve_seconds!r} 秒"),
        ),
        (
            "道具应用预算（instrument_apply_budget_seconds）",
            _esc(f"{timing.instrument_apply_budget_seconds!r} 秒"),
        ),
        (
            "举报检查预算（report_check_budget_seconds）",
            _esc(f"{timing.report_check_budget_seconds!r} 秒"),
        ),
        (
            "场景准备最大尝试次数（setup_max_attempts）",
            _esc(str(timing.setup_max_attempts)),
        ),
        (
            "金额输入最大尝试次数（amount_entry_max_attempts）",
            _esc(str(timing.amount_entry_max_attempts)),
        ),
        ("保存最大尝试次数（save_max_attempts）", _esc(str(timing.save_max_attempts))),
    ]
    parts.append(_data_table(("时序项", "值"), timing_rows))
    return "".join(parts)


def _render_model_snapshot(title: str, snapshot: ModelSnapshot) -> str:
    config_name_text: str = (
        snapshot.config_name if snapshot.config_name != "" else "（空，无命名配置）"
    )
    rows: list[tuple[str, str]] = [
        ("模型 ID（model_id）", _esc(snapshot.model_id)),
        ("配置名（config_name）", _esc(config_name_text)),
        ("参数数量", _esc(str(len(snapshot.parameters)))),
    ]
    parts: list[str] = [_caption(title), _kv_table(rows)]
    if not snapshot.parameters:
        parts.append(_note("参数快照为空（0 项）。"))
        return "".join(parts)
    parameter_rows: list[tuple[str, ...]] = []
    for index, parameter in enumerate(snapshot.parameters, start=1):
        parameter_rows.append(
            (
                _esc(str(index)),
                _esc(parameter.name),
                _esc(parameter_kind_label(parameter.kind)),
                _esc(format_model_parameter_value(parameter)),
            )
        )
    parts.append(_data_table(("序号", "参数名", "类型", "值"), parameter_rows))
    return "".join(parts)


def _render_provenance(provenance: RunProvenance | None) -> str:
    if provenance is None:
        return (
            _caption("模型参数与版本未采集")
            + _note(
                "本局记录的 provenance 为空：未采集应用版本、图鉴摘要、权重摘要、"
                "校准/布局版本，以及估价/出价两个模型的实际参数快照。历史参数无法还原；"
                "这里不使用当前默认值或当前图鉴信息替代，也不作推断。"
            )
        )
    rows: list[tuple[str, str]] = [
        ("应用版本（app_version）", _esc(provenance.app_version)),
        (
            "图鉴 schema 版本（catalog_schema_version）",
            _esc(str(provenance.catalog_schema_version)),
        ),
        ("图鉴摘要（catalog_digest）", _esc(provenance.catalog_digest)),
        ("权重摘要（weights_digest）", _esc(provenance.weights_digest)),
        ("校准版本（calibration_version）", _esc(provenance.calibration_version)),
        ("布局版本（layout_version）", _esc(provenance.layout_version)),
    ]
    parts: list[str] = [_kv_table(rows)]
    parts.append(
        _render_model_snapshot("估价模型参数快照（valuation_model）", provenance.valuation_model)
    )
    parts.append(
        _render_model_snapshot("出价模型参数快照（bidding_model）", provenance.bidding_model)
    )
    return "".join(parts)


def _render_round(
    round_record: RoundRecord, catalog_index: Mapping[int, CatalogItem]
) -> str:
    snapshot: RoundObservation = round_record.final_snapshot
    parts: list[str] = []
    parts.append(
        _h3(
            f"第 {round_record.round_no} 回合（R{round_record.round_no}）— "
            f"{ROUND_OUTCOME_LABELS[round_record.outcome]}"
            f"（{round_record.outcome.value}）"
        )
    )
    if round_record.outcome is RoundOutcome.EXITED:
        parts.append(
            _warn("本回合以退出结束：不进入最终出价；退出局无结算、无真值。")
        )

    # ---- 最终快照
    box_text: str = "未识别（None）" if snapshot.box is None else snapshot.box.value
    buff_text: str = "未识别（None）" if snapshot.buff is None else snapshot.buff.value
    if snapshot.used_instrument_this_round is None:
        used_instrument_text: str = "未观测（None，不能解读为未使用）"
    else:
        used_instrument_text = snapshot.used_instrument_this_round.value
    estimate_text: str = (
        "0（未读到）"
        if snapshot.system_estimate == 0
        else format_money(snapshot.system_estimate)
    )
    parts.append(_h4("最终快照（final_snapshot）"))
    parts.append(
        _kv_table(
            [
                ("场地（venue）", _esc(snapshot.venue.value)),
                ("角色（assistant）", _esc(snapshot.assistant.value)),
                ("箱子（box）", _esc(box_text)),
                ("场地 buff（buff）", _esc(buff_text)),
                ("系统估价（system_estimate）", _esc(estimate_text)),
                ("资产（assets）", _esc(format_money(snapshot.assets))),
                (
                    "本回合使用道具（used_instrument_this_round）",
                    _esc(used_instrument_text),
                ),
            ]
        )
    )
    parts.append(_caption("玩家（4 人，来自 final_snapshot.players）"))
    parts.append(_render_players(snapshot))
    parts.append(_caption(f"情报（infos，共 {len(snapshot.infos)} 条）"))
    parts.append(_render_infos(snapshot.infos))
    parts.append(_caption(f"累计网格（grid，共 {len(snapshot.grid)} 条）"))
    parts.append(
        _render_grid(
            snapshot.grid,
            catalog_index,
            empty_text="累计网格为空（0 条）。",
        )
    )

    # ---- 道具决策
    parts.append(_h4("道具决策（instrument_decision）"))
    parts.append(_render_instrument_decision(round_record.instrument_decision))

    # ---- 条件评估
    parts.append(_h4("条件评估"))
    round_evaluation: ConditionEvaluation | None = round_record.condition_evaluation
    decision_evaluation: ConditionEvaluation | None = (
        round_record.instrument_decision.conditions
    )
    if round_evaluation is not None:
        parts.append(_render_condition_evaluation(round_evaluation))
        if decision_evaluation is not None and decision_evaluation != round_evaluation:
            parts.append(_caption("道具决策内嵌的条件评估（instrument_decision.conditions）"))
            parts.append(_render_condition_evaluation(decision_evaluation))
    elif decision_evaluation is not None:
        parts.append(_render_condition_evaluation(decision_evaluation))
    else:
        parts.append(_note("无条件评估记录（本回合非条件策略，或策略未启用）。"))

    # ---- 道具动作与回执
    parts.append(_h4("道具动作与回执（instrument_action / instrument_skip_reason）"))
    if round_record.instrument_skip_reason is None:
        skip_row: str = _esc("无")
    else:
        skip_row = _bilingual(
            INSTRUMENT_SKIP_REASON_LABELS[round_record.instrument_skip_reason],
            round_record.instrument_skip_reason.value,
        )
    parts.append(_kv_table([("道具跳过原因（instrument_skip_reason）", skip_row)]))
    instrument_action: ActionRecord | None = round_record.instrument_action
    if instrument_action is None:
        parts.append(_note("无道具动作记录（未使用道具、策略未命中或动作未发送）。"))
    else:
        parts.append(_render_action(instrument_action, caption="道具动作回执（1/1）"))

    # ---- 估价
    parts.append(_h4("估价（valuation）"))
    parts.append(_render_valuation(round_record.valuation))

    # ---- 举报检查
    parts.append(_h4("举报检查（report_check）"))
    parts.append(_render_report_check(round_record.report_check, snapshot.players))

    # ---- 出价决策
    parts.append(_h4("出价决策（bidding，模型建议）"))
    parts.append(_render_bidding(round_record.bidding))

    # ---- 退出决策
    parts.append(_h4("退出决策（exit_decision）"))
    parts.append(_render_exit_decision(round_record.exit_decision))

    # ---- 最终出价计划
    parts.append(_h4("最终出价计划（final_bid_plan）"))
    parts.append(
        _render_final_bid_plan(
            round_record.final_bid_plan,
            round_record.bidding,
            round_outcome=round_record.outcome,
        )
    )

    # ---- 出价/退出动作
    parts.append(_h4(f"出价动作（bid_actions，共 {len(round_record.bid_actions)} 条）"))
    parts.append(
        _render_actions(
            round_record.bid_actions,
            label="出价动作",
            empty_text="无出价动作记录。",
        )
    )
    parts.append(_h4(f"退出动作（exit_actions，共 {len(round_record.exit_actions)} 条）"))
    parts.append(
        _render_actions(
            round_record.exit_actions,
            label="退出动作",
            empty_text="无退出动作记录。",
        )
    )
    return "".join(parts)


def _record_outcome(record: GameRecord) -> HistoryOutcome:
    if record.end_kind is GameEndKind.EXITED:
        return HistoryOutcome.EXITED
    result: GameResult | None = record.result
    if result is None:
        raise ValueError("已结算对局缺少 result，无法确定结果")
    if result is GameResult.SELF_WON:
        return HistoryOutcome.SELF_WON
    if result is GameResult.OTHER_WON:
        return HistoryOutcome.OTHER_WON
    if result is GameResult.NO_SALE:
        return HistoryOutcome.NO_SALE
    raise ValueError(f"未知的对局结果：{result!r}")


def _render_basic_info(record: GameRecord, zone: tzinfo) -> str:
    outcome: HistoryOutcome = _record_outcome(record)
    if outcome is HistoryOutcome.EXITED:
        result_text: str = "无（退出局不结算）"
    elif record.result is not None:
        result_text = _bilingual(RESULT_LABELS[record.result], record.result.value)
    else:
        result_text = "无"
    rows: list[tuple[str, str]] = [
        ("game_id", _esc(record.game_id)),
        ("run_id", _esc(record.run_id)),
        ("局序号（game_index）", _esc(str(record.game_index))),
        (
            "开始时间（本地）",
            _esc(format_local_datetime_with_offset(record.started_at, zone)),
        ),
        (
            "完成时间（本地）",
            _esc(format_local_datetime_with_offset(record.finished_at, zone)),
        ),
        (
            "结束类型（end_kind）",
            _bilingual(END_KIND_LABELS[record.end_kind], record.end_kind.value),
        ),
        ("结果（result）", _esc(result_text)),
        ("回合数", _esc(str(len(record.rounds)))),
        (
            "退出/结算",
            _esc(
                "退出，无结算、无真值"
                if outcome is HistoryOutcome.EXITED
                else "正常结算（无退出）"
            ),
        ),
    ]
    parts: list[str] = [_kv_table(rows)]
    settlement: SettlementObservation | None = record.settlement
    if outcome is HistoryOutcome.EXITED or settlement is None:
        parts.append(
            _warn(
                "退出，无结算、无真值：不展示成交价、实际价值、收益、奖励金，"
                "也不展示最终真值网格；缺失值不显示为 0。"
            )
        )
        return "".join(parts)
    winner_text: str = (
        settlement.winner_name if settlement.winner_name != "" else "无（流拍）"
    )
    parts.append(_caption("结算（settlement）"))
    parts.append(
        _kv_table(
            [
                ("胜者（winner_name）", _esc(winner_text)),
                ("成交价（deal_price）", _esc(format_money(settlement.deal_price))),
                ("实际价值（actual_value）", _esc(format_money(settlement.actual_value))),
                (
                    "收益（profit_loss，正数为盈利、负数为亏损）",
                    _esc(format_signed_money(settlement.profit_loss)),
                ),
                ("奖励金（bonus）", _esc(format_money(settlement.bonus))),
                (
                    "结果（result）",
                    _bilingual(RESULT_LABELS[settlement.result], settlement.result.value),
                ),
            ]
        )
    )
    return "".join(parts)


def _short_local_datetime(value: datetime, zone: tzinfo) -> str:
    """详情摘要用的简短本地时间：精确到分钟，不带时区后缀。"""
    return value.astimezone(zone).strftime("%Y-%m-%d %H:%M")


def _display_model_label(label: str | None, fallback: str) -> str:
    """模型/配置显示名：优先使用调用方传入的 label，缺省才回退原始 ID。"""
    if isinstance(label, str) and label.strip() != "":
        return label
    return fallback


def _truth_item_name(item_id: int, catalog_index: Mapping[int, CatalogItem]) -> str:
    """真值藏品名：已知用图鉴名；未知或图鉴缺失按 ``#id 未知藏品``，不猜名。"""
    if item_id != UNKNOWN_ITEM_ID:
        item: CatalogItem | None = catalog_index.get(item_id)
        if item is not None:
            return item.name
    return f"#{item_id} 未知藏品"


def _round_action_text(round_record: RoundRecord) -> str:
    if round_record.outcome is not RoundOutcome.EXITED:
        return "出价"
    decision: ExitDecision | None = round_record.exit_decision
    if decision is not None and decision.reason in (
        ExitDecisionReason.MODEL_SUGGESTED,
        ExitDecisionReason.THRESHOLD_TRIGGERED,
        ExitDecisionReason.ESTIMATE_UNKNOWN,
    ):
        return f"退出 · {EXIT_REASON_LABELS[decision.reason]}"
    return "退出"


def _round_suggestion_text(round_record: RoundRecord) -> str:
    bidding: BiddingRecord | None = round_record.bidding
    if bidding is not None:
        text: str = format_money(bidding.bid_decision)
        if bidding.suggest_exit:
            text += "（建议退出）"
        return text
    decision: ExitDecision | None = round_record.exit_decision
    if decision is not None and decision.suggest_exit:
        return "建议退出"
    return EMPTY_AMOUNT


def _render_key_rounds(record: GameRecord) -> str:
    """最多 6 行的回合摘要表，只展示用户回看所需的关键回合字段。"""
    rows: list[tuple[str, ...]] = []
    for round_record in record.rounds:
        snapshot: RoundObservation = round_record.final_snapshot
        estimate_text: str = (
            EMPTY_AMOUNT
            if snapshot.system_estimate == 0
            else format_money(snapshot.system_estimate)
        )
        plan: FinalBidPlan | None = round_record.final_bid_plan
        final_text: str = (
            format_money(plan.final_bid)
            if plan is not None and plan.allowed
            else EMPTY_AMOUNT
        )
        instrument = snapshot.used_instrument_this_round
        instrument_text: str = EMPTY_AMOUNT if instrument is None else instrument.value
        rows.append(
            (
                _esc(f"R{round_record.round_no}"),
                _esc(_round_action_text(round_record)),
                _esc(estimate_text),
                _esc(_round_suggestion_text(round_record)),
                _esc(final_text),
                _esc(instrument_text),
            )
        )
    return _data_table(
        ("回合", "结果/操作", "系统估价", "模型建议", "最终出价", "使用道具"),
        rows,
    )


def _render_truth_items(
    settlement: SettlementObservation, catalog_index: Mapping[int, CatalogItem]
) -> str:
    truth: tuple[GridItem, ...] = settlement.final_grid
    if not truth:
        return _note("无真值藏品")
    rows: list[tuple[str, ...]] = []
    for item in truth:
        value_text: str = (
            "未知" if item.value == UNKNOWN_VALUE else format_money(item.value)
        )
        rows.append(
            (
                _esc(_truth_item_name(item.item_id, catalog_index)),
                _esc(value_text),
                _esc(item.quality.value),
            )
        )
    return _data_table(("藏品名称", "价值", "品质"), rows)


def render_game_detail(
    record: GameRecord,
    catalog: JsonCatalog,
    *,
    local_tz: tzinfo | None = None,
    valuation_model_label: str | None = None,
    valuation_config_label: str | None = None,
    bidding_model_label: str | None = None,
) -> str:
    """渲染面向用户的一屏式对局摘要 HTML（可直接给 ``QTextBrowser.setHtml``）。

    保留结果与时间、购买方、结算金额、对局设置摘要、关键回合与最终真值藏品。
    模型/配置优先使用调用方传入的显示名；未传时才回退配置里的原始 ID。退出局只
    显示一次退出状态，不出现结算金额或真值区。所有动态文本经 ``html.escape``；
    不执行脚本、不引入外部资源。
    """

    if not isinstance(record, GameRecord):
        raise TypeError("record 必须是 GameRecord")
    catalog_index: dict[int, CatalogItem] = _catalog_index(catalog)
    zone: tzinfo = resolve_local_timezone(local_tz)
    outcome: HistoryOutcome = _record_outcome(record)
    is_exited: bool = outcome is HistoryOutcome.EXITED
    settlement: SettlementObservation | None = (
        None if is_exited else record.settlement
    )
    config: RunConfig = record.config
    valuation_model_text: str = _display_model_label(
        valuation_model_label, config.valuation_model_id
    )
    valuation_config_text: str = _display_model_label(
        valuation_config_label, config.valuation_config
    )
    bidding_model_text: str = _display_model_label(
        bidding_model_label, config.bidding_model_id
    )

    parts: list[str] = ['<html><body style="font-size:10pt;">']
    parts.append(f'<h1 style="{_H1_STYLE}">对局详情</h1>')
    parts.append(_h2("对局摘要"))
    summary_rows: list[tuple[str, str]] = [
        (
            "结果",
            f'<span style="color:{_OUTCOME_COLORS[outcome]}; font-weight:bold;">'
            f"{_esc(outcome_label(outcome))}</span>",
        ),
        ("开始时间", _esc(_short_local_datetime(record.started_at, zone))),
        ("完成时间", _esc(_short_local_datetime(record.finished_at, zone))),
    ]
    if not is_exited and settlement is not None:
        winner_text: str = (
            settlement.winner_name if settlement.winner_name != "" else "无"
        )
        summary_rows.extend(
            [
                ("购买方", _esc(winner_text)),
                ("成交价", _esc(format_money(settlement.deal_price))),
                ("实际价值", _esc(format_money(settlement.actual_value))),
                ("收益", _esc(format_signed_money(settlement.profit_loss))),
                ("奖励金", _esc(format_money(settlement.bonus))),
            ]
        )
    parts.append(_kv_table(summary_rows))
    if is_exited or settlement is None:
        parts.append(_warn("已退出，无结算与真值藏品"))

    parts.append(_h2("对局设置"))
    parts.append(
        _kv_table(
            [
                ("场地", _esc(config.venue.value)),
                ("角色", _esc(config.assistant.value)),
                ("仪器组", _esc(config.instrument_group.value)),
                ("估价模型", _esc(valuation_model_text)),
                ("估价配置", _esc(valuation_config_text)),
                ("出价模型", _esc(bidding_model_text)),
            ]
        )
    )

    parts.append(_h2("关键回合"))
    parts.append(_render_key_rounds(record))

    if not is_exited and settlement is not None:
        parts.append(_h2(f"真值藏品（{len(settlement.final_grid)} 件）"))
        parts.append(_render_truth_items(settlement, catalog_index))

    parts.append("</body></html>")
    return "".join(parts)


def render_notice(title: str, message: str) -> str:
    """渲染一条安全的提示页（详情未选/缺失/错误时的占位）。"""
    if not isinstance(title, str) or not isinstance(message, str):
        raise TypeError("render_notice 需要 str")
    return (
        "<html><body>"
        f'<h2 style="{_H2_STYLE}">{_esc(title)}</h2>'
        f'<p style="{_MUTED_STYLE}">{_esc(message)}</p>'
        "</body></html>"
    )
