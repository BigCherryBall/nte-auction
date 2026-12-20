"""SQLite 只读查询：筛选/分页摘要与完整 ``GameRecord`` 还原。

本模块只执行 SELECT，不写入、不修补数据。读出的每一列都经过显式运行时检查；
未知枚举值、缺失子行、分组字段不完整或领域构造校验失败统一抛
``StorageDataError``，不把损坏数据静默降级成空值。
"""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import TypeVar

from nte_auction.domain.actions import ActionRecord, InputReceipt
from nte_auction.domain.config import (
    ConditionRule,
    InstrumentPolicy,
    RunConfig,
    TimingConfig,
)
from nte_auction.domain.decisions import (
    BiddingRecord,
    ConditionEvaluation,
    ConditionOutcome,
    ExitDecision,
    FinalBidPlan,
    InstrumentDecision,
    ReportCheckRecord,
    ReportSkipReason,
    ValuationRecord,
)
from nte_auction.domain.enums import (
    ActionKind,
    ActionLedgerStatus,
    BidGateRejection,
    BoxType,
    ConditionCombinator,
    ConditionKind,
    DispatchStatus,
    ExitDecisionReason,
    ExitStrategy,
    GameEndKind,
    GameResult,
    InstrumentBranch,
    InstrumentGroup,
    InstrumentId,
    InstrumentPolicyMode,
    InstrumentSkipReason,
    RoundOutcome,
    Venue,
)
from nte_auction.domain.observations import (
    PlayerLevelObservation,
    RoundObservation,
    SettlementObservation,
)
from nte_auction.domain.provenance import RunProvenance
from nte_auction.domain.records import GameRecord, RoundRecord
from nte_auction.models.bidding import AssistantRole, BiddingIntent, BudgetRule, Player
from nte_auction.models.catalog import ItemType, Quality
from nte_auction.models.contracts import FieldBuff, MAX_ROUND
from nte_auction.models.geometry import GridPos, GridShape
from nte_auction.models.snapshot import (
    ModelParameter,
    ModelSnapshot,
    ParameterKind,
)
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

from .codecs import InfoKind, encode_bool, encode_enum, encode_int, encode_timestamp
from .errors import StorageDataError
from .query import (
    GameFilter,
    GamePage,
    GameSettlement,
    GameSummary,
    HistoryOutcome,
    ItemOccurrence,
)

_EnumT = TypeVar("_EnumT", bound=Enum)


def list_game_summaries(
    connection: sqlite3.Connection,
    query: GameFilter,
    *,
    limit: int,
    offset: int,
) -> GamePage:
    """按完成时间倒序查询一页摘要；``total`` 是同一筛选条件下的总数。"""
    _ensure_all_games_have_config(connection)
    where: _Where = _build_where(query)
    count_sql: str = (
        "SELECT COUNT(*) AS total FROM games g "
        "LEFT JOIN game_config c ON c.game_id = g.game_id"
        + where.sql
    )
    total_row: sqlite3.Row | None = connection.execute(count_sql, where.params).fetchone()
    if total_row is None:
        raise StorageDataError("历史摘要总数查询没有返回行")
    total: int = _row_int(total_row, "total", "历史摘要总数")

    list_sql: str = (
        "SELECT g.game_id, g.run_id, g.game_index, g.started_at, g.finished_at, "
        "g.end_kind, g.result, g.winner_name, g.deal_price, g.actual_value, "
        "g.profit_loss, g.bonus, g.box, g.buff, "
        "c.venue, c.assistant, c.valuation_model_id, c.valuation_config, "
        "c.bidding_model_id, "
        "(SELECT COUNT(*) FROM game_rounds r WHERE r.game_id = g.game_id) AS round_count "
        "FROM games g LEFT JOIN game_config c ON c.game_id = g.game_id"
        + where.sql
        + " ORDER BY g.finished_at DESC, g.id DESC LIMIT ? OFFSET ?"
    )
    rows: list[sqlite3.Row] = connection.execute(
        list_sql,
        where.params + (encode_int(limit), encode_int(offset)),
    ).fetchall()
    items: list[GameSummary] = []
    try:
        for row in rows:
            items.append(_summary_from_row(row))
    except StorageDataError:
        raise
    except ValueError as exc:
        raise StorageDataError(f"历史摘要数据不合法：{exc}") from exc
    return GamePage(
        items=tuple(items),
        total=total,
        limit=limit,
        offset=offset,
    )


def count_games(connection: sqlite3.Connection, query: GameFilter) -> int:
    """返回满足筛选条件的局数。"""
    _ensure_all_games_have_config(connection)
    where: _Where = _build_where(query)
    sql: str = (
        "SELECT COUNT(*) AS total FROM games g "
        "LEFT JOIN game_config c ON c.game_id = g.game_id"
        + where.sql
    )
    row: sqlite3.Row | None = connection.execute(sql, where.params).fetchone()
    if row is None:
        raise StorageDataError("历史局数查询没有返回行")
    return _row_int(row, "total", "历史局数")


def item_occurrences(
    connection: sqlite3.Connection, query: GameFilter
) -> tuple[ItemOccurrence, ...]:
    """只从真值网格 ``game_items`` 统计出现次数；未知 item_id=0 排除。"""
    _ensure_all_games_have_config(connection)
    where: _Where = _build_where(query, extra_clauses=("gi.item_id > 0",))
    sql: str = (
        "SELECT gi.item_id AS item_id, COUNT(*) AS occurrence_count, "
        "COUNT(DISTINCT gi.game_id) AS game_count "
        "FROM game_items gi "
        "JOIN games g ON g.game_id = gi.game_id "
        "LEFT JOIN game_config c ON c.game_id = g.game_id"
        + where.sql
        + " GROUP BY gi.item_id ORDER BY gi.item_id ASC"
    )
    rows: list[sqlite3.Row] = connection.execute(sql, where.params).fetchall()
    try:
        return tuple(
            ItemOccurrence(
                item_id=_row_int(row, "item_id", "藏品出现统计"),
                occurrence_count=_row_int(
                    row, "occurrence_count", "藏品出现统计"
                ),
                game_count=_row_int(row, "game_count", "藏品出现统计"),
            )
            for row in rows
        )
    except StorageDataError:
        raise
    except ValueError as exc:
        raise StorageDataError(f"藏品出现统计数据不合法：{exc}") from exc


def load_game(connection: sqlite3.Connection, game_id: str) -> GameRecord | None:
    """读取一整局并还原 ``GameRecord``；不存在返回 ``None``。"""
    row: sqlite3.Row | None = connection.execute(
        "SELECT game_id, run_id, game_index, started_at, finished_at, end_kind, "
        "result, winner_name, deal_price, actual_value, profit_loss, bonus, "
        "catalog_schema_version "
        "FROM games WHERE game_id = ?",
        (game_id,),
    ).fetchone()
    if row is None:
        return None
    try:
        return _load_game_from_row(connection, row)
    except StorageDataError:
        raise
    except ValueError as exc:
        raise StorageDataError(f"game_id={game_id!r} 的记录无法还原：{exc}") from exc


def _load_game_from_row(
    connection: sqlite3.Connection, row: sqlite3.Row
) -> GameRecord:
    game_id: str = _row_text(row, "game_id", "games")
    run_id: str = _row_text(row, "run_id", "games")
    game_index: int = _row_int(row, "game_index", "games")
    started_at: datetime = _row_timestamp(row, "started_at", "games")
    finished_at: datetime = _row_timestamp(row, "finished_at", "games")
    end_kind: GameEndKind = _row_enum(GameEndKind, row, "end_kind", "games")
    result: GameResult | None = _row_optional_enum(GameResult, row, "result", "games")
    config: RunConfig = _load_config(connection, game_id)
    game_catalog_version: int = _row_int(row, "catalog_schema_version", "games")
    if (
        config.provenance is not None
        and config.provenance.catalog_schema_version != game_catalog_version
    ):
        raise StorageDataError(
            f"game_id={game_id!r} 的 games.catalog_schema_version 与 provenance 不一致"
        )
    rounds: tuple[RoundRecord, ...] = _load_rounds(connection, game_id)

    settlement: SettlementObservation | None
    if end_kind is GameEndKind.EXITED:
        _ensure_null(
            row,
            (
                "winner_name",
                "deal_price",
                "actual_value",
                "profit_loss",
                "bonus",
            ),
            f"games({game_id}) 退出局结算字段",
        )
        if _has_any(connection, "game_items", "game_id = ?", (game_id,)):
            raise StorageDataError(f"game_id={game_id!r} 是退出局，却存在最终真值网格")
        settlement = None
    else:
        winner_name: str = _row_text(row, "winner_name", "games")
        deal_price: int = _row_int(row, "deal_price", "games")
        actual_value: int = _row_int(row, "actual_value", "games")
        profit_loss: int = _row_int(row, "profit_loss", "games")
        bonus: int = _row_int(row, "bonus", "games")
        final_grid: tuple[GridItem, ...] = _load_grid_rows(
            connection,
            "game_items",
            "game_id = ?",
            (game_id,),
        )
        if result is None:
            raise StorageDataError(f"game_id={game_id!r} 是结算局但 result 为空")
        settlement = SettlementObservation(
            result=result,
            winner_name=winner_name,
            deal_price=deal_price,
            actual_value=actual_value,
            profit_loss=profit_loss,
            bonus=bonus,
            final_grid=final_grid,
        )

    return GameRecord(
        run_id=run_id,
        game_id=game_id,
        game_index=game_index,
        config=config,
        started_at=started_at,
        finished_at=finished_at,
        end_kind=end_kind,
        result=result,
        rounds=rounds,
        settlement=settlement,
    )


def _summary_from_row(row: sqlite3.Row) -> GameSummary:
    game_id: str = _row_text(row, "game_id", "摘要")
    end_kind: GameEndKind = _row_enum(GameEndKind, row, "end_kind", "摘要")
    result: GameResult | None = _row_optional_enum(GameResult, row, "result", "摘要")
    outcome: HistoryOutcome = _outcome_from(end_kind, result)
    settlement: GameSettlement | None
    if end_kind is GameEndKind.EXITED:
        _ensure_null(
            row,
            (
                "winner_name",
                "deal_price",
                "actual_value",
                "profit_loss",
                "bonus",
            ),
            f"games({game_id}) 退出局结算字段",
        )
        settlement = None
    else:
        if result is None:
            raise StorageDataError(f"game_id={game_id!r} 是结算局但 result 为空")
        settlement = GameSettlement(
            result=result,
            winner_name=_row_text(row, "winner_name", "摘要"),
            deal_price=_row_int(row, "deal_price", "摘要"),
            actual_value=_row_int(row, "actual_value", "摘要"),
            profit_loss=_row_int(row, "profit_loss", "摘要"),
            bonus=_row_int(row, "bonus", "摘要"),
        )
    return GameSummary(
        game_id=game_id,
        run_id=_row_text(row, "run_id", "摘要"),
        game_index=_row_int(row, "game_index", "摘要"),
        started_at=_row_timestamp(row, "started_at", "摘要"),
        finished_at=_row_timestamp(row, "finished_at", "摘要"),
        venue=_row_enum(Venue, row, "venue", "摘要"),
        assistant=_row_enum(AssistantRole, row, "assistant", "摘要"),
        box=_row_optional_enum(BoxType, row, "box", "摘要"),
        buff=_row_optional_enum(FieldBuff, row, "buff", "摘要"),
        valuation_model_id=_row_text(row, "valuation_model_id", "摘要"),
        valuation_config=_row_text(row, "valuation_config", "摘要"),
        bidding_model_id=_row_text(row, "bidding_model_id", "摘要"),
        outcome=outcome,
        settlement=settlement,
        round_count=_row_int(row, "round_count", "摘要"),
    )


def _outcome_from(end_kind: GameEndKind, result: GameResult | None) -> HistoryOutcome:
    if end_kind is GameEndKind.EXITED:
        if result is not None:
            raise StorageDataError("退出局不应带 GameResult")
        return HistoryOutcome.EXITED
    if result is GameResult.SELF_WON:
        return HistoryOutcome.SELF_WON
    if result is GameResult.OTHER_WON:
        return HistoryOutcome.OTHER_WON
    if result is GameResult.NO_SALE:
        return HistoryOutcome.NO_SALE
    raise StorageDataError("结算局缺少合法 GameResult")


@dataclass(frozen=True, slots=True)
class _Where:
    sql: str
    params: tuple[str, ...]


def _build_where(
    query: GameFilter, *, extra_clauses: Sequence[str] = ()
) -> _Where:
    clauses: list[str] = list(extra_clauses)
    params: list[str] = []
    if query.started_from is not None:
        clauses.append("g.started_at >= ?")
        params.append(
            encode_timestamp(query.started_from, field_name="GameFilter.started_from")
        )
    if query.started_to is not None:
        clauses.append("g.started_at <= ?")
        params.append(
            encode_timestamp(query.started_to, field_name="GameFilter.started_to")
        )
    if query.finished_from is not None:
        clauses.append("g.finished_at >= ?")
        params.append(
            encode_timestamp(query.finished_from, field_name="GameFilter.finished_from")
        )
    if query.finished_to is not None:
        clauses.append("g.finished_at <= ?")
        params.append(
            encode_timestamp(query.finished_to, field_name="GameFilter.finished_to")
        )
    if query.venue is not None:
        clauses.append("c.venue = ?")
        params.append(encode_enum(query.venue))
    if query.assistant is not None:
        clauses.append("c.assistant = ?")
        params.append(encode_enum(query.assistant))
    if query.box is not None:
        clauses.append("g.box = ?")
        params.append(encode_enum(query.box))
    if query.buff is not None:
        clauses.append("g.buff = ?")
        params.append(encode_enum(query.buff))
    if query.valuation_model_id is not None:
        clauses.append("c.valuation_model_id = ?")
        params.append(query.valuation_model_id)
    if query.valuation_config is not None:
        clauses.append("c.valuation_config = ?")
        params.append(query.valuation_config)
    if query.bidding_model_id is not None:
        clauses.append("c.bidding_model_id = ?")
        params.append(query.bidding_model_id)
    if query.outcome is HistoryOutcome.EXITED:
        clauses.append("g.end_kind = ?")
        params.append(encode_enum(GameEndKind.EXITED))
    elif query.outcome is not None:
        clauses.append("g.result = ?")
        params.append(query.outcome.value)

    for column, int_range in (
        ("g.deal_price", query.deal_price),
        ("g.actual_value", query.actual_value),
        ("g.profit_loss", query.profit_loss),
    ):
        if int_range is None:
            continue
        # 只要提供了金额范围（即使 IntRange.all() 无界），就只匹配有金额的结算局；
        # EXITED 的金额列为 NULL，不参与任何金额筛选。
        clauses.append(f"{column} IS NOT NULL")
        if int_range.has_lower:
            clauses.append(f"{column} >= CAST(? AS INTEGER)")
            params.append(encode_int(int_range.lower))
        if int_range.has_upper:
            clauses.append(f"{column} <= CAST(? AS INTEGER)")
            params.append(encode_int(int_range.upper))

    sql: str = " WHERE " + " AND ".join(clauses) if clauses else ""
    return _Where(sql=sql, params=tuple(params))


# ---------------------------------------------------------------------------
# 基础行读取
# ---------------------------------------------------------------------------


def _is_null(row: sqlite3.Row, column: str) -> bool:
    _ensure_column(row, column, "行")
    return row[column] is None


def _ensure_column(row: sqlite3.Row, column: str, context: str) -> None:
    if column not in row.keys():
        raise StorageDataError(f"{context} 缺少列 {column!r}")


def _row_text(row: sqlite3.Row, column: str, context: str) -> str:
    _ensure_column(row, column, context)
    if type(row[column]) is str:
        value: str = row[column]
        return value
    raise StorageDataError(f"{context}.{column} 应为 TEXT，实际 {row[column]!r}")


def _row_optional_text(row: sqlite3.Row, column: str, context: str) -> str | None:
    if _is_null(row, column):
        return None
    return _row_text(row, column, context)


def _row_int(row: sqlite3.Row, column: str, context: str) -> int:
    _ensure_column(row, column, context)
    if type(row[column]) is not int:
        raise StorageDataError(f"{context}.{column} 应为 INTEGER，实际 {row[column]!r}")
    value: int = row[column]
    return value


def _row_float(row: sqlite3.Row, column: str, context: str) -> float:
    _ensure_column(row, column, context)
    if type(row[column]) is not str:
        raise StorageDataError(
            f"{context}.{column} 应为 float.hex() 文本，实际 {row[column]!r}"
        )
    text: str = row[column]
    try:
        converted: float = float.fromhex(text)
    except (ValueError, OverflowError) as exc:
        raise StorageDataError(
            f"{context}.{column} 不是合法 float.hex() 文本：{text!r}"
        ) from exc
    if not math.isfinite(converted):
        raise StorageDataError(f"{context}.{column} 不是有限浮点数：{text!r}")
    if converted.hex() != text:
        raise StorageDataError(
            f"{context}.{column} 不是规范的 float.hex() 表示：{text!r}"
        )
    return converted


def _row_bool(row: sqlite3.Row, column: str, context: str) -> bool:
    _ensure_column(row, column, context)
    if type(row[column]) is int and row[column] == 1:
        return True
    if type(row[column]) is int and row[column] == 0:
        return False
    raise StorageDataError(f"{context}.{column} 应为 0/1，实际 {row[column]!r}")


def _row_enum(
    enum_type: type[_EnumT],
    row: sqlite3.Row,
    column: str,
    context: str,
) -> _EnumT:
    text: str = _row_text(row, column, context)
    return _decode_enum(enum_type, text, f"{context}.{column}")


def _row_optional_enum(
    enum_type: type[_EnumT],
    row: sqlite3.Row,
    column: str,
    context: str,
) -> _EnumT | None:
    if _is_null(row, column):
        return None
    return _row_enum(enum_type, row, column, context)


def _decode_enum(enum_type: type[_EnumT], text: str, context: str) -> _EnumT:
    for member in enum_type:
        if member.value == text:
            return member
    raise StorageDataError(f"{context} 含未知枚举值：{text!r}")


def _row_timestamp(row: sqlite3.Row, column: str, context: str) -> datetime:
    text: str = _row_text(row, column, context)
    try:
        value: datetime = datetime.fromisoformat(text)
    except ValueError as exc:
        raise StorageDataError(f"{context}.{column} 不是 ISO 时间：{text!r}") from exc
    if value.tzinfo is None or value.utcoffset() is None:
        raise StorageDataError(f"{context}.{column} 缺少时区：{text!r}")
    return value.astimezone(timezone.utc)


def _ensure_null(
    row: sqlite3.Row, columns: Sequence[str], context: str
) -> None:
    for column in columns:
        if not _is_null(row, column):
            raise StorageDataError(f"{context} 在无主体时不应有 {column} 值")


def _ensure_null_columns(
    row: sqlite3.Row, columns: Sequence[str], context: str
) -> None:
    for column in columns:
        if not _is_null(row, column):
            raise StorageDataError(f"{context}.{column} 在对应结构缺失时应为 NULL")


def _has_any(
    connection: sqlite3.Connection,
    table: str,
    where_sql: str,
    params: tuple[str, ...],
) -> bool:
    row: sqlite3.Row | None = connection.execute(
        f"SELECT 1 FROM {table} WHERE {where_sql} LIMIT 1", params
    ).fetchone()
    return row is not None


def _ensure_all_games_have_config(connection: sqlite3.Connection) -> None:
    """所有只读列表/计数/统计入口对缺配置的坏库一致 fail-closed。"""
    row: sqlite3.Row | None = connection.execute(
        "SELECT 1 FROM games g LEFT JOIN game_config c "
        "ON c.game_id = g.game_id WHERE c.game_id IS NULL LIMIT 1"
    ).fetchone()
    if row is not None:
        raise StorageDataError("存在缺少 game_config 的对局，历史数据不完整")


def _ensure_contiguous(seqs: Sequence[int], context: str) -> None:
    for expected, actual in enumerate(seqs):
        if actual != expected:
            raise StorageDataError(
                f"{context} 的顺序号必须从 0 连续递增：第 {expected} 项实际为 {actual}"
            )


# ---------------------------------------------------------------------------
# 配置快照
# ---------------------------------------------------------------------------


def _load_config(connection: sqlite3.Connection, game_id: str) -> RunConfig:
    row: sqlite3.Row | None = connection.execute(
        "SELECT * FROM game_config WHERE game_id = ?", (game_id,)
    ).fetchone()
    if row is None:
        raise StorageDataError(f"game_id={game_id!r} 缺少 game_config")

    round_rows: list[sqlite3.Row] = connection.execute(
        "SELECT round_no, exit_threshold, instrument_mode, condition_combinator "
        "FROM config_rounds WHERE game_id = ? ORDER BY round_no",
        (game_id,),
    ).fetchall()
    if len(round_rows) != MAX_ROUND:
        raise StorageDataError(
            f"game_id={game_id!r} 的 config_rounds 应有 {MAX_ROUND} 行，"
            f"实际 {len(round_rows)} 行"
        )
    modes: dict[int, InstrumentPolicyMode] = {}
    combinators: dict[int, ConditionCombinator] = {}
    thresholds: list[int] = []
    for expected_round, round_row in enumerate(round_rows, start=1):
        round_no: int = _row_int(round_row, "round_no", "config_rounds")
        if round_no != expected_round:
            raise StorageDataError(
                f"game_id={game_id!r} 的 config_rounds 回合号不连续：{round_no}"
            )
        thresholds.append(_row_int(round_row, "exit_threshold", "config_rounds"))
        modes[round_no] = _row_enum(
            InstrumentPolicyMode, round_row, "instrument_mode", "config_rounds"
        )
        combinators[round_no] = _row_enum(
            ConditionCombinator,
            round_row,
            "condition_combinator",
            "config_rounds",
        )

    primary, fallback = _load_policy_instruments(connection, game_id)
    conditions: dict[int, list[ConditionRule]] = _load_policy_conditions(
        connection, game_id
    )
    policies: list[InstrumentPolicy] = []
    for round_no in range(1, MAX_ROUND + 1):
        policies.append(
            InstrumentPolicy(
                mode=modes[round_no],
                primary_order=tuple(primary.get(round_no, [])),
                fallback_order=tuple(fallback.get(round_no, [])),
                conditions=tuple(conditions.get(round_no, [])),
                combinator=combinators[round_no],
            )
        )

    adjustments: dict[int, int] = {}
    for adjustment_row in connection.execute(
        "SELECT item_id, adjustment FROM config_budget_adjustments "
        "WHERE game_id = ? ORDER BY item_id",
        (game_id,),
    ).fetchall():
        adjustments[
            _row_int(adjustment_row, "item_id", "config_budget_adjustments")
        ] = _row_int(adjustment_row, "adjustment", "config_budget_adjustments")

    return RunConfig(
        venue=_row_enum(Venue, row, "venue", "game_config"),
        assistant=_row_enum(AssistantRole, row, "assistant", "game_config"),
        instrument_group=_row_enum(
            InstrumentGroup, row, "instrument_group", "game_config"
        ),
        budget_rule=BudgetRule(
            budget_ratio=_row_float(row, "budget_ratio", "game_config"),
            budget_offset=_row_int(row, "budget_offset", "game_config"),
            special_item_budget_adjustments=adjustments,
        ),
        round_instrument_policies=tuple(policies),
        exit_strategy=_row_enum(ExitStrategy, row, "exit_strategy", "game_config"),
        round_exit_thresholds=tuple(thresholds),
        valuation_model_id=_row_text(row, "valuation_model_id", "game_config"),
        valuation_config=_row_text(row, "valuation_config", "game_config"),
        bidding_model_id=_row_text(row, "bidding_model_id", "game_config"),
        report_check_enabled=_row_bool(row, "report_check_enabled", "game_config"),
        required_min_assets=_row_int(row, "required_min_assets", "game_config"),
        max_games=_row_int(row, "max_games", "game_config"),
        timing=TimingConfig(
            poll_interval_seconds=_row_float(
                row, "poll_interval_seconds", "game_config"
            ),
            observation_timeout_seconds=_row_float(
                row, "observation_timeout_seconds", "game_config"
            ),
            action_timeout_seconds=_row_float(
                row, "action_timeout_seconds", "game_config"
            ),
            result_timeout_seconds=_row_float(
                row, "result_timeout_seconds", "game_config"
            ),
            round_time_budget_seconds=_row_float(
                row, "round_time_budget_seconds", "game_config"
            ),
            bid_reserve_seconds=_row_float(
                row, "bid_reserve_seconds", "game_config"
            ),
            instrument_apply_budget_seconds=_row_float(
                row, "instrument_apply_budget_seconds", "game_config"
            ),
            report_check_budget_seconds=_row_float(
                row, "report_check_budget_seconds", "game_config"
            ),
            setup_max_attempts=_row_int(row, "setup_max_attempts", "game_config"),
            amount_entry_max_attempts=_row_int(
                row, "amount_entry_max_attempts", "game_config"
            ),
            save_max_attempts=_row_int(row, "save_max_attempts", "game_config"),
        ),
        provenance=_load_provenance(connection, game_id),
    )


def _load_policy_instruments(
    connection: sqlite3.Connection, game_id: str
) -> tuple[dict[int, list[InstrumentId]], dict[int, list[InstrumentId]]]:
    primary: dict[int, list[InstrumentId]] = {}
    fallback: dict[int, list[InstrumentId]] = {}
    rows: list[sqlite3.Row] = connection.execute(
        "SELECT round_no, branch, seq, instrument_id FROM config_policy_instruments "
        "WHERE game_id = ? ORDER BY round_no, branch, seq",
        (game_id,),
    ).fetchall()
    for row in rows:
        round_no: int = _row_int(row, "round_no", "config_policy_instruments")
        if not 1 <= round_no <= MAX_ROUND:
            raise StorageDataError(f"config_policy_instruments.round_no 越界：{round_no}")
        branch: InstrumentBranch = _row_enum(
            InstrumentBranch, row, "branch", "config_policy_instruments"
        )
        seq: int = _row_int(row, "seq", "config_policy_instruments")
        target: dict[int, list[InstrumentId]] = (
            primary if branch is InstrumentBranch.PRIMARY else fallback
        )
        bucket: list[InstrumentId] = target.setdefault(round_no, [])
        if seq != len(bucket):
            raise StorageDataError(
                f"config_policy_instruments({round_no}, {branch.value}) 顺序号不连续"
            )
        bucket.append(
            _row_enum(InstrumentId, row, "instrument_id", "config_policy_instruments")
        )
    return primary, fallback


def _load_policy_conditions(
    connection: sqlite3.Connection, game_id: str
) -> dict[int, list[ConditionRule]]:
    condition_rows: list[sqlite3.Row] = connection.execute(
        "SELECT round_no, rule_index, kind, enabled, box, buff, threshold "
        "FROM config_conditions WHERE game_id = ? ORDER BY round_no, rule_index",
        (game_id,),
    ).fetchall()

    shapes: dict[tuple[int, int], list[GridShape]] = {}
    for row in connection.execute(
        "SELECT round_no, rule_index, seq, rows, cols FROM config_condition_shapes "
        "WHERE game_id = ? ORDER BY round_no, rule_index, seq",
        (game_id,),
    ).fetchall():
        key: tuple[int, int] = (
            _row_int(row, "round_no", "config_condition_shapes"),
            _row_int(row, "rule_index", "config_condition_shapes"),
        )
        seq: int = _row_int(row, "seq", "config_condition_shapes")
        bucket: list[GridShape] = shapes.setdefault(key, [])
        if seq != len(bucket):
            raise StorageDataError("config_condition_shapes 顺序号不连续")
        bucket.append(
            GridShape(
                rows=_row_int(row, "rows", "config_condition_shapes"),
                cols=_row_int(row, "cols", "config_condition_shapes"),
            )
        )

    qualities: dict[tuple[int, int], list[Quality]] = {}
    for row in connection.execute(
        "SELECT round_no, rule_index, seq, quality FROM config_condition_qualities "
        "WHERE game_id = ? ORDER BY round_no, rule_index, seq",
        (game_id,),
    ).fetchall():
        key: tuple[int, int] = (
            _row_int(row, "round_no", "config_condition_qualities"),
            _row_int(row, "rule_index", "config_condition_qualities"),
        )
        seq: int = _row_int(row, "seq", "config_condition_qualities")
        bucket_quality: list[Quality] = qualities.setdefault(key, [])
        if seq != len(bucket_quality):
            raise StorageDataError("config_condition_qualities 顺序号不连续")
        bucket_quality.append(
            _row_enum(Quality, row, "quality", "config_condition_qualities")
        )

    by_round: dict[int, list[ConditionRule]] = {}
    for row in condition_rows:
        round_no: int = _row_int(row, "round_no", "config_conditions")
        rule_index: int = _row_int(row, "rule_index", "config_conditions")
        if not 1 <= round_no <= MAX_ROUND or rule_index < 0:
            raise StorageDataError("config_conditions 回合/条件序号越界")
        bucket_rules: list[ConditionRule] = by_round.setdefault(round_no, [])
        if rule_index != len(bucket_rules):
            raise StorageDataError("config_conditions 规则序号不连续")
        key: tuple[int, int] = (round_no, rule_index)
        bucket_rules.append(
            ConditionRule(
                kind=_row_enum(ConditionKind, row, "kind", "config_conditions"),
                enabled=_row_bool(row, "enabled", "config_conditions"),
                shapes=tuple(shapes.pop(key, [])),
                qualities=tuple(qualities.pop(key, [])),
                box=_row_optional_enum(BoxType, row, "box", "config_conditions"),
                buff=_row_optional_enum(
                    FieldBuff, row, "buff", "config_conditions"
                ),
                threshold=_row_int(row, "threshold", "config_conditions"),
            )
        )
    if shapes or qualities:
        raise StorageDataError("配置条件子表存在无主引用")
    return by_round


# ---------------------------------------------------------------------------
# 运行溯源快照（P6/P7 装配提供；缺失表示“未采集”，不是空参数）
# ---------------------------------------------------------------------------


def _load_provenance(
    connection: sqlite3.Connection, game_id: str
) -> RunProvenance | None:
    row: sqlite3.Row | None = connection.execute(
        "SELECT app_version, catalog_schema_version, catalog_digest, weights_digest, "
        "calibration_version, layout_version FROM game_provenance WHERE game_id = ?",
        (game_id,),
    ).fetchone()
    snapshot_rows: list[sqlite3.Row] = connection.execute(
        "SELECT role, model_id, config_name FROM game_model_snapshots "
        "WHERE game_id = ? ORDER BY role",
        (game_id,),
    ).fetchall()
    if row is None:
        if snapshot_rows:
            raise StorageDataError(
                f"game_id={game_id!r} 缺少 game_provenance，却存在模型快照"
            )
        return None

    snapshots: dict[str, ModelSnapshot] = {}
    for snapshot_row in snapshot_rows:
        role: str = _row_text(snapshot_row, "role", "game_model_snapshots")
        if role not in ("valuation", "bidding"):
            raise StorageDataError(f"game_model_snapshots.role 未知：{role!r}")
        if role in snapshots:
            raise StorageDataError(f"game_model_snapshots.role 重复：{role!r}")
        snapshots[role] = _load_model_snapshot(
            connection,
            game_id,
            role,
            _row_text(snapshot_row, "model_id", "game_model_snapshots"),
            _row_text(snapshot_row, "config_name", "game_model_snapshots"),
        )
    if set(snapshots) != {"valuation", "bidding"}:
        raise StorageDataError(
            f"game_id={game_id!r} 的模型快照必须恰好包含 valuation 与 bidding"
        )
    return RunProvenance(
        app_version=_row_text(row, "app_version", "game_provenance"),
        catalog_schema_version=_row_int(
            row, "catalog_schema_version", "game_provenance"
        ),
        catalog_digest=_row_text(row, "catalog_digest", "game_provenance"),
        weights_digest=_row_text(row, "weights_digest", "game_provenance"),
        calibration_version=_row_text(
            row, "calibration_version", "game_provenance"
        ),
        layout_version=_row_text(row, "layout_version", "game_provenance"),
        valuation_model=snapshots["valuation"],
        bidding_model=snapshots["bidding"],
    )


def _load_model_snapshot(
    connection: sqlite3.Connection,
    game_id: str,
    role: str,
    model_id: str,
    config_name: str,
) -> ModelSnapshot:
    context: str = f"game_model_parameters(game={game_id}, role={role})"
    parameter_rows: list[sqlite3.Row] = connection.execute(
        "SELECT seq, name, kind, int_value, float_value, bool_value, string_value "
        "FROM game_model_parameters WHERE game_id = ? AND role = ? ORDER BY seq",
        (game_id, role),
    ).fetchall()
    seqs: list[int] = [
        _row_int(parameter_row, "seq", context) for parameter_row in parameter_rows
    ]
    _ensure_contiguous(seqs, context)
    known_seqs: set[int] = set(seqs)

    items_by_param: dict[int, list[sqlite3.Row]] = {}
    for item_row in connection.execute(
        "SELECT param_seq, seq, int_value, float_value "
        "FROM game_model_parameter_items WHERE game_id = ? AND role = ? "
        "ORDER BY param_seq, seq",
        (game_id, role),
    ).fetchall():
        param_seq: int = _row_int(item_row, "param_seq", f"{context} items")
        if param_seq not in known_seqs:
            raise StorageDataError(
                f"{context} 的参数值子行引用了不存在的参数 seq={param_seq}"
            )
        bucket: list[sqlite3.Row] = items_by_param.setdefault(param_seq, [])
        bucket.append(item_row)
    for param_seq, item_rows in items_by_param.items():
        item_seqs: list[int] = [
            _row_int(item_row, "seq", f"{context} items")
            for item_row in item_rows
        ]
        _ensure_contiguous(item_seqs, f"{context} items(param_seq={param_seq})")

    parameters: list[ModelParameter] = []
    for parameter_row in parameter_rows:
        param_seq: int = _row_int(parameter_row, "seq", context)
        param_context: str = f"{context} seq={param_seq}"
        name: str = _row_text(parameter_row, "name", param_context)
        kind: ParameterKind = _row_enum(
            ParameterKind, parameter_row, "kind", param_context
        )
        item_rows: list[sqlite3.Row] = items_by_param.pop(param_seq, [])
        if kind is ParameterKind.INT:
            _ensure_null_columns(
                parameter_row,
                ("float_value", "bool_value", "string_value"),
                param_context,
            )
            _ensure_no_parameter_items(item_rows, param_context)
            parameters.append(
                ModelParameter.from_int(
                    name, _row_int(parameter_row, "int_value", param_context)
                )
            )
        elif kind is ParameterKind.FLOAT:
            _ensure_null_columns(
                parameter_row,
                ("int_value", "bool_value", "string_value"),
                param_context,
            )
            _ensure_no_parameter_items(item_rows, param_context)
            parameters.append(
                ModelParameter.from_float(
                    name, _row_float(parameter_row, "float_value", param_context)
                )
            )
        elif kind is ParameterKind.BOOL:
            _ensure_null_columns(
                parameter_row,
                ("int_value", "float_value", "string_value"),
                param_context,
            )
            _ensure_no_parameter_items(item_rows, param_context)
            parameters.append(
                ModelParameter.from_bool(
                    name, _row_bool(parameter_row, "bool_value", param_context)
                )
            )
        elif kind is ParameterKind.STRING:
            _ensure_null_columns(
                parameter_row,
                ("int_value", "float_value", "bool_value"),
                param_context,
            )
            _ensure_no_parameter_items(item_rows, param_context)
            parameters.append(
                ModelParameter.from_string(
                    name, _row_text(parameter_row, "string_value", param_context)
                )
            )
        elif kind is ParameterKind.INT_TUPLE:
            _ensure_null_columns(
                parameter_row,
                ("int_value", "float_value", "bool_value", "string_value"),
                param_context,
            )
            values: list[int] = []
            for item_row in item_rows:
                _ensure_null_columns(item_row, ("float_value",), param_context)
                values.append(_row_int(item_row, "int_value", param_context))
            parameters.append(ModelParameter.from_int_tuple(name, tuple(values)))
        elif kind is ParameterKind.FLOAT_TUPLE:
            _ensure_null_columns(
                parameter_row,
                ("int_value", "float_value", "bool_value", "string_value"),
                param_context,
            )
            float_values: list[float] = []
            for item_row in item_rows:
                _ensure_null_columns(item_row, ("int_value",), param_context)
                float_values.append(
                    _row_float(item_row, "float_value", param_context)
                )
            parameters.append(
                ModelParameter.from_float_tuple(name, tuple(float_values))
            )
        else:  # pragma: no cover - 枚举分支穷尽
            raise StorageDataError(f"{param_context} 含未支持参数类型：{kind!r}")
    if items_by_param:
        raise StorageDataError(f"{context} 存在无主参数值子行")
    return ModelSnapshot(
        model_id=model_id,
        config_name=config_name,
        parameters=tuple(parameters),
    )


def _ensure_no_parameter_items(
    item_rows: Sequence[sqlite3.Row], context: str
) -> None:
    if item_rows:
        raise StorageDataError(f"{context} 是标量参数，却存在 tuple 值子行")


# ---------------------------------------------------------------------------
# 回合与子表
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _PlayerRow:
    player_index: int
    name: str
    assistant: AssistantRole
    is_myself: bool
    has_exited: bool


def _load_rounds(
    connection: sqlite3.Connection, game_id: str
) -> tuple[RoundRecord, ...]:
    rows: list[sqlite3.Row] = connection.execute(
        "SELECT * FROM game_rounds WHERE game_id = ? ORDER BY round_no",
        (game_id,),
    ).fetchall()
    if not rows:
        raise StorageDataError(f"game_id={game_id!r} 没有任何回合记录")
    records: list[RoundRecord] = []
    for expected_round, row in enumerate(rows, start=1):
        round_no: int = _row_int(row, "round_no", "game_rounds")
        if round_no != expected_round:
            raise StorageDataError(
                f"game_id={game_id!r} 的回合号不连续：期望 {expected_round}，"
                f"实际 {round_no}"
            )
        records.append(_load_round(connection, row))
    return tuple(records)


def _load_round(connection: sqlite3.Connection, row: sqlite3.Row) -> RoundRecord:
    context: str = "game_rounds"
    game_id: str = _row_text(row, "game_id", context)
    round_no: int = _row_int(row, "round_no", context)
    players: tuple[Player, ...] = _load_players(connection, game_id, round_no)
    grid: tuple[GridItem, ...] = _load_grid_rows(
        connection,
        "round_grid_items",
        "game_id = ? AND round_no = ?",
        (game_id, encode_int(round_no)),
    )
    infos: tuple[InfoObservation, ...] = _load_infos(connection, game_id, round_no)
    snapshot: RoundObservation = RoundObservation(
        round_no=round_no,
        venue=_row_enum(Venue, row, "venue", context),
        assistant=_row_enum(AssistantRole, row, "assistant", context),
        box=_row_optional_enum(BoxType, row, "box", context),
        buff=_row_optional_enum(FieldBuff, row, "buff", context),
        players=players,
        grid=grid,
        infos=infos,
        system_estimate=_row_int(row, "system_estimate", context),
        assets=_row_int(row, "assets", context),
        used_instrument_this_round=_row_optional_enum(
            InstrumentId, row, "used_instrument_this_round", context
        ),
    )
    evaluations: dict[str, ConditionEvaluation] = _load_condition_evaluations(
        connection, game_id, round_no
    )
    actions: dict[str, list[ActionRecord]] = _load_actions(connection, game_id, round_no)
    report_check: ReportCheckRecord | None = _load_report_check(
        connection, row, game_id, round_no
    )
    instrument_decision: InstrumentDecision = InstrumentDecision(
        round_no=round_no,
        mode=_row_enum(InstrumentPolicyMode, row, "decision_mode", context),
        branch=_row_enum(InstrumentBranch, row, "decision_branch", context),
        chosen=_row_optional_enum(InstrumentId, row, "decision_chosen", context),
        skip_reason=_row_optional_enum(
            InstrumentSkipReason, row, "decision_skip_reason", context
        ),
        conditions=evaluations.get("instrument"),
    )
    return RoundRecord(
        round_no=round_no,
        final_snapshot=snapshot,
        instrument_decision=instrument_decision,
        outcome=_row_enum(RoundOutcome, row, "outcome", context),
        condition_evaluation=evaluations.get("record"),
        instrument_skip_reason=_row_optional_enum(
            InstrumentSkipReason, row, "instrument_skip_reason", context
        ),
        instrument_action=actions.get("instrument", [])[0]
        if actions.get("instrument")
        else None,
        valuation=_load_valuation(row),
        report_check=report_check,
        bidding=_load_bidding(row),
        exit_decision=_load_exit_decision(row),
        exit_actions=tuple(actions.get("exit", [])),
        final_bid_plan=_load_bid_plan(row),
        bid_actions=tuple(actions.get("bid", [])),
    )


def _load_players(
    connection: sqlite3.Connection, game_id: str, round_no: int
) -> tuple[Player, ...]:
    context: str = "round_players"
    player_rows: list[sqlite3.Row] = connection.execute(
        "SELECT player_index, name, assistant, is_myself, has_exited "
        "FROM round_players WHERE game_id = ? AND round_no = ? ORDER BY player_index",
        (game_id, encode_int(round_no)),
    ).fetchall()
    if len(player_rows) != 4:
        raise StorageDataError(
            f"round_players(game={game_id}, round={round_no}) 应有 4 人，"
            f"实际 {len(player_rows)} 人"
        )
    parsed: list[_PlayerRow] = []
    for expected_index, player_row in enumerate(player_rows):
        player_index: int = _row_int(player_row, "player_index", context)
        if player_index != expected_index:
            raise StorageDataError(
                f"round_players(game={game_id}, round={round_no}) 玩家序号不连续"
            )
        parsed.append(
            _PlayerRow(
                player_index=player_index,
                name=_row_text(player_row, "name", context),
                assistant=_row_enum(AssistantRole, player_row, "assistant", context),
                is_myself=_row_bool(player_row, "is_myself", context),
                has_exited=_row_bool(player_row, "has_exited", context),
            )
        )

    bids: dict[int, list[int]] = {}
    instruments: dict[int, list[int]] = {}
    for history_row in connection.execute(
        "SELECT player_index, history_round, bidding_value, instrument_value "
        "FROM round_player_histories WHERE game_id = ? AND round_no = ? "
        "ORDER BY player_index, history_round",
        (game_id, encode_int(round_no)),
    ).fetchall():
        player_index: int = _row_int(
            history_row, "player_index", "round_player_histories"
        )
        if not 0 <= player_index < 4:
            raise StorageDataError(
                f"round_player_histories.player_index 越界：{player_index}"
            )
        history_round: int = _row_int(
            history_row, "history_round", "round_player_histories"
        )
        bid_bucket: list[int] = bids.setdefault(player_index, [])
        instrument_bucket: list[int] = instruments.setdefault(player_index, [])
        if history_round != len(bid_bucket) + 1:
            raise StorageDataError(
                f"round_player_histories(game={game_id}, round={round_no}, "
                f"player={player_index}) 历史回合不连续"
            )
        bid_bucket.append(
            _row_int(history_row, "bidding_value", "round_player_histories")
        )
        instrument_bucket.append(
            _row_int(history_row, "instrument_value", "round_player_histories")
        )

    players: list[Player] = []
    for item in parsed:
        player_bids: list[int] = bids.get(item.player_index, [])
        player_instruments: list[int] = instruments.get(item.player_index, [])
        if len(player_bids) != MAX_ROUND or len(player_instruments) != MAX_ROUND:
            raise StorageDataError(
                f"round_player_histories 玩家 {item.player_index} 应有 {MAX_ROUND} 轮历史，"
                f"实际 {len(player_bids)}/{len(player_instruments)}"
            )
        players.append(
            Player(
                name=item.name,
                assistant=item.assistant,
                is_myself=item.is_myself,
                has_exited=item.has_exited,
                bidding_history=tuple(player_bids),
                instrument_history=tuple(player_instruments),
            )
        )
    return tuple(players)


def _load_grid_rows(
    connection: sqlite3.Connection,
    table: str,
    where_sql: str,
    params: tuple[str, ...],
) -> tuple[GridItem, ...]:
    rows: list[sqlite3.Row] = connection.execute(
        f"SELECT * FROM {table} WHERE {where_sql} ORDER BY seq", params
    ).fetchall()
    seqs: list[int] = [_row_int(row, "seq", table) for row in rows]
    _ensure_contiguous(seqs, table)
    items: list[GridItem] = []
    for row in rows:
        items.append(_grid_item_from_row(row, f"{table}(seq={_row_int(row, 'seq', table)})"))
    return tuple(items)


def _grid_item_from_row(row: sqlite3.Row, context: str) -> GridItem:
    pos_row_present: bool = not _is_null(row, "pos_row")
    pos_col_present: bool = not _is_null(row, "pos_col")
    display_row_present: bool = not _is_null(row, "display_row")
    display_col_present: bool = not _is_null(row, "display_col")
    shape_rows_present: bool = not _is_null(row, "shape_rows")
    shape_cols_present: bool = not _is_null(row, "shape_cols")
    if pos_row_present != pos_col_present:
        raise StorageDataError(f"{context} 的 pos_row/pos_col 只写了一列")
    if display_row_present != display_col_present:
        raise StorageDataError(f"{context} 的 display_row/display_col 只写了一列")
    if shape_rows_present != shape_cols_present:
        raise StorageDataError(f"{context} 的 shape_rows/shape_cols 只写了一列")
    if pos_row_present != shape_rows_present:
        raise StorageDataError(f"{context} 的轮廓与左上角坐标未成对出现")

    pos: GridPos | None = None
    if pos_row_present:
        pos = GridPos(
            row=_row_int(row, "pos_row", context),
            col=_row_int(row, "pos_col", context),
        )
    display: GridPos | None = None
    if display_row_present:
        display = GridPos(
            row=_row_int(row, "display_row", context),
            col=_row_int(row, "display_col", context),
        )
    shape: GridShape | None = None
    if shape_rows_present:
        shape = GridShape(
            rows=_row_int(row, "shape_rows", context),
            cols=_row_int(row, "shape_cols", context),
        )
    return GridItem(
        pos=pos,
        display=display,
        item_id=_row_int(row, "item_id", context),
        value=_row_int(row, "value", context),
        quality=_row_enum(Quality, row, "quality", context),
        shape=shape,
        item_type=_row_enum(ItemType, row, "item_type", context),
    )


def _load_infos(
    connection: sqlite3.Connection, game_id: str, round_no: int
) -> tuple[InfoObservation, ...]:
    rows: list[sqlite3.Row] = connection.execute(
        "SELECT seq, kind, is_public, n, value, cells, quality FROM round_infos "
        "WHERE game_id = ? AND round_no = ? ORDER BY seq",
        (game_id, encode_int(round_no)),
    ).fetchall()
    seqs: list[int] = [_row_int(row, "seq", "round_infos") for row in rows]
    _ensure_contiguous(seqs, "round_infos")
    known_seqs: set[int] = set(seqs)

    set_qualities: dict[int, list[Quality]] = {}
    for quality_row in connection.execute(
        "SELECT info_seq, seq, quality FROM round_info_qualities "
        "WHERE game_id = ? AND round_no = ? ORDER BY info_seq, seq",
        (game_id, encode_int(round_no)),
    ).fetchall():
        info_seq: int = _row_int(quality_row, "info_seq", "round_info_qualities")
        if info_seq not in known_seqs:
            raise StorageDataError(
                f"round_info_qualities 引用了不存在的 info_seq={info_seq}"
            )
        seq: int = _row_int(quality_row, "seq", "round_info_qualities")
        bucket: list[Quality] = set_qualities.setdefault(info_seq, [])
        if seq != len(bucket):
            raise StorageDataError("round_info_qualities 顺序号不连续")
        bucket.append(
            _row_enum(Quality, quality_row, "quality", "round_info_qualities")
        )

    infos: list[InfoObservation] = []
    for row in rows:
        seq: int = _row_int(row, "seq", "round_infos")
        context: str = f"round_infos(game={game_id}, round={round_no}, seq={seq})"
        kind: InfoKind = _row_enum(InfoKind, row, "kind", context)
        is_public: bool = _row_bool(row, "is_public", context)
        child_qualities: list[Quality] = set_qualities.get(seq, [])
        if kind is InfoKind.TOTAL_COUNT:
            _ensure_null_columns(row, ("value", "cells", "quality"), context)
            _ensure_no_child_qualities(child_qualities, context)
            infos.append(TotalCount(n=_row_int(row, "n", context), is_public=is_public))
        elif kind is InfoKind.TIER_COUNT:
            _ensure_null_columns(row, ("value", "cells"), context)
            _ensure_no_child_qualities(child_qualities, context)
            infos.append(
                TierCount(
                    quality=_row_enum(Quality, row, "quality", context),
                    n=_row_int(row, "n", context),
                    is_public=is_public,
                )
            )
        elif kind is InfoKind.TIER_SET_COUNT:
            _ensure_null_columns(row, ("value", "cells", "quality"), context)
            infos.append(
                TierSetCount(
                    qualities=tuple(child_qualities),
                    n=_row_int(row, "n", context),
                    is_public=is_public,
                )
            )
        elif kind is InfoKind.TOTAL_CELLS:
            _ensure_null_columns(row, ("value", "cells", "quality"), context)
            _ensure_no_child_qualities(child_qualities, context)
            infos.append(TotalCells(n=_row_int(row, "n", context), is_public=is_public))
        elif kind is InfoKind.TIER_CELLS:
            _ensure_null_columns(row, ("value", "cells"), context)
            _ensure_no_child_qualities(child_qualities, context)
            infos.append(
                TierCells(
                    quality=_row_enum(Quality, row, "quality", context),
                    n=_row_int(row, "n", context),
                    is_public=is_public,
                )
            )
        elif kind is InfoKind.TIER_SUM:
            _ensure_null_columns(row, ("n", "cells"), context)
            _ensure_no_child_qualities(child_qualities, context)
            infos.append(
                TierSum(
                    quality=_row_enum(Quality, row, "quality", context),
                    value=_row_int(row, "value", context),
                    is_public=is_public,
                )
            )
        elif kind is InfoKind.TIER_AVG:
            _ensure_null_columns(row, ("n", "cells"), context)
            _ensure_no_child_qualities(child_qualities, context)
            infos.append(
                TierAvg(
                    quality=_row_enum(Quality, row, "quality", context),
                    value=_row_int(row, "value", context),
                    is_public=is_public,
                )
            )
        elif kind is InfoKind.CELLS_AVG:
            _ensure_null_columns(row, ("n", "quality"), context)
            _ensure_no_child_qualities(child_qualities, context)
            infos.append(
                CellsAvg(
                    cells=_row_int(row, "cells", context),
                    value=_row_int(row, "value", context),
                    is_public=is_public,
                )
            )
        else:  # pragma: no cover - 枚举分支穷尽；防止未来新增成员漏处理
            raise StorageDataError(f"{context} 含未支持的情报类型：{kind!r}")
    return tuple(infos)


def _ensure_no_child_qualities(qualities: Sequence[Quality], context: str) -> None:
    if qualities:
        raise StorageDataError(f"{context} 不是 TierSetCount，却带 qualities 子行")


def _load_condition_evaluations(
    connection: sqlite3.Connection, game_id: str, round_no: int
) -> dict[str, ConditionEvaluation]:
    rows: list[sqlite3.Row] = connection.execute(
        "SELECT owner, previous_round, combinator, satisfied, total_cells, "
        "total_cells_precise FROM round_condition_evaluations "
        "WHERE game_id = ? AND round_no = ? ORDER BY owner",
        (game_id, encode_int(round_no)),
    ).fetchall()
    evaluations: dict[str, ConditionEvaluation] = {}
    for row in rows:
        owner: str = _row_text(row, "owner", "round_condition_evaluations")
        context: str = f"round_condition_evaluations(owner={owner})"
        if owner not in ("record", "instrument"):
            raise StorageDataError(f"{context} 的 owner 非法")
        outcomes_rows: list[sqlite3.Row] = connection.execute(
            "SELECT seq, rule_index, kind, enabled, satisfied "
            "FROM round_condition_outcomes WHERE game_id = ? AND round_no = ? "
            "AND owner = ? ORDER BY seq",
            (game_id, encode_int(round_no), owner),
        ).fetchall()
        outcome_seqs: list[int] = [
            _row_int(outcome_row, "seq", "round_condition_outcomes")
            for outcome_row in outcomes_rows
        ]
        _ensure_contiguous(outcome_seqs, "round_condition_outcomes")
        outcomes: list[ConditionOutcome] = []
        for outcome_row in outcomes_rows:
            outcomes.append(
                ConditionOutcome(
                    rule_index=_row_int(
                        outcome_row, "rule_index", "round_condition_outcomes"
                    ),
                    kind=_row_enum(
                        ConditionKind, outcome_row, "kind", "round_condition_outcomes"
                    ),
                    enabled=_row_bool(
                        outcome_row, "enabled", "round_condition_outcomes"
                    ),
                    satisfied=_row_bool(
                        outcome_row, "satisfied", "round_condition_outcomes"
                    ),
                )
            )
        evaluations[owner] = ConditionEvaluation(
            round_no=round_no,
            previous_round=_row_int(row, "previous_round", context),
            combinator=_row_enum(ConditionCombinator, row, "combinator", context),
            outcomes=tuple(outcomes),
            satisfied=_row_bool(row, "satisfied", context),
            total_cells=_row_int(row, "total_cells", context),
            total_cells_precise=_row_bool(row, "total_cells_precise", context),
        )
    return evaluations


def _load_actions(
    connection: sqlite3.Connection, game_id: str, round_no: int
) -> dict[str, list[ActionRecord]]:
    rows: list[sqlite3.Row] = connection.execute(
        "SELECT category, seq, attempt_id, action_kind, target, receipt_round_no, "
        "dispatch_status, sent_at, error, ledger_status, effect_confirmed "
        "FROM round_actions WHERE game_id = ? AND round_no = ? "
        "ORDER BY category, seq",
        (game_id, encode_int(round_no)),
    ).fetchall()
    buckets: dict[str, list[ActionRecord]] = {}
    seqs: dict[str, list[int]] = {}
    for row in rows:
        category: str = _row_text(row, "category", "round_actions")
        if category not in ("instrument", "exit", "bid"):
            raise StorageDataError(f"round_actions.category 未知：{category!r}")
        seq: int = _row_int(row, "seq", "round_actions")
        seqs.setdefault(category, []).append(seq)
        buckets.setdefault(category, []).append(_action_from_row(row, category))
    for category, values in seqs.items():
        _ensure_contiguous(values, f"round_actions({category})")
    instrument_actions: list[ActionRecord] = buckets.get("instrument", [])
    if len(instrument_actions) > 1:
        raise StorageDataError(
            f"round_actions(game={game_id}, round={round_no}) "
            f"instrument 动作最多 1 条，实际 {len(instrument_actions)} 条"
        )
    return buckets


def _action_from_row(row: sqlite3.Row, category: str) -> ActionRecord:
    context: str = f"round_actions({category})"
    receipt: InputReceipt = InputReceipt(
        attempt_id=_row_text(row, "attempt_id", context),
        action=_row_enum(ActionKind, row, "action_kind", context),
        target=_row_text(row, "target", context),
        round_no=_row_int(row, "receipt_round_no", context),
        dispatch_status=_row_enum(DispatchStatus, row, "dispatch_status", context),
        sent_at=_row_float(row, "sent_at", context),
        error=_row_optional_text(row, "error", context),
    )
    return ActionRecord(
        receipt=receipt,
        ledger_status=_row_optional_enum(
            ActionLedgerStatus, row, "ledger_status", context
        ),
        effect_confirmed=_row_bool(row, "effect_confirmed", context),
    )


def _load_report_check(
    connection: sqlite3.Connection,
    row: sqlite3.Row,
    game_id: str,
    round_no: int,
) -> ReportCheckRecord | None:
    level_rows: list[sqlite3.Row] = connection.execute(
        "SELECT seq, player_index, level FROM round_report_levels "
        "WHERE game_id = ? AND round_no = ? ORDER BY seq",
        (game_id, encode_int(round_no)),
    ).fetchall()
    exited_rows: list[sqlite3.Row] = connection.execute(
        "SELECT seq, player_index FROM round_report_newly_exited "
        "WHERE game_id = ? AND round_no = ? ORDER BY seq",
        (game_id, encode_int(round_no)),
    ).fetchall()
    context: str = f"game_rounds(game={game_id}, round={round_no}) report_check"
    if _is_null(row, "report_performed"):
        if not _is_null(row, "report_skip_reason") or level_rows or exited_rows:
            raise StorageDataError(f"{context} 无主体却有举报子行或 skip_reason")
        return None

    level_seqs: list[int] = [
        _row_int(level_row, "seq", "round_report_levels") for level_row in level_rows
    ]
    _ensure_contiguous(level_seqs, "round_report_levels")
    levels: list[PlayerLevelObservation] = []
    for level_row in level_rows:
        levels.append(
            PlayerLevelObservation(
                player_index=_row_int(level_row, "player_index", "round_report_levels"),
                level=_row_int(level_row, "level", "round_report_levels"),
            )
        )
    exited_seqs: list[int] = [
        _row_int(exited_row, "seq", "round_report_newly_exited")
        for exited_row in exited_rows
    ]
    _ensure_contiguous(exited_seqs, "round_report_newly_exited")
    newly_exited: list[int] = [
        _row_int(exited_row, "player_index", "round_report_newly_exited")
        for exited_row in exited_rows
    ]
    return ReportCheckRecord(
        performed=_row_bool(row, "report_performed", context),
        levels=tuple(levels),
        newly_exited_player_indices=tuple(newly_exited),
        skip_reason=_row_optional_enum(
            ReportSkipReason, row, "report_skip_reason", context
        ),
    )


def _load_valuation(row: sqlite3.Row) -> ValuationRecord | None:
    context: str = "game_rounds 估价"
    remaining: tuple[str, ...] = (
        "valuation_distribution_mean",
        "valuation_p10",
        "valuation_p25",
        "valuation_p50",
        "valuation_p75",
        "valuation_p90",
        "valuation_point_method",
        "valuation_config_name",
        "valuation_known_value",
        "valuation_unknown_expected_value",
        "valuation_reliability",
    )
    if _is_null(row, "valuation_price_estimate"):
        _ensure_null_columns(row, remaining, context)
        return None
    distribution: ValueDistribution = ValueDistribution(
        mean=_row_int(row, "valuation_distribution_mean", context),
        p10=_row_int(row, "valuation_p10", context),
        p25=_row_int(row, "valuation_p25", context),
        p50=_row_int(row, "valuation_p50", context),
        p75=_row_int(row, "valuation_p75", context),
        p90=_row_int(row, "valuation_p90", context),
    )
    return ValuationRecord(
        price_estimate=_row_int(row, "valuation_price_estimate", context),
        distribution=distribution,
        point_method=_row_text(row, "valuation_point_method", context),
        config_name=_row_text(row, "valuation_config_name", context),
        known_value=_row_int(row, "valuation_known_value", context),
        unknown_expected_value=_row_int(
            row, "valuation_unknown_expected_value", context
        ),
        reliability=_row_enum(Reliability, row, "valuation_reliability", context),
    )


def _load_bidding(row: sqlite3.Row) -> BiddingRecord | None:
    context: str = "game_rounds 出价模型记录"
    if _is_null(row, "bidding_bid_decision"):
        _ensure_null_columns(row, ("bidding_suggest_exit", "bidding_intent"), context)
        return None
    return BiddingRecord(
        bid_decision=_row_int(row, "bidding_bid_decision", context),
        suggest_exit=_row_bool(row, "bidding_suggest_exit", context),
        intent=_row_enum(BiddingIntent, row, "bidding_intent", context),
    )


def _load_exit_decision(row: sqlite3.Row) -> ExitDecision | None:
    context: str = "game_rounds 退出决策"
    remaining: tuple[str, ...] = (
        "exit_suggest_exit",
        "exit_system_estimate",
        "exit_threshold",
        "exit_requested",
        "exit_reason",
    )
    if _is_null(row, "exit_strategy"):
        _ensure_null_columns(row, remaining, context)
        return None
    return ExitDecision(
        round_no=_row_int(row, "round_no", context),
        strategy=_row_enum(ExitStrategy, row, "exit_strategy", context),
        suggest_exit=_row_bool(row, "exit_suggest_exit", context),
        system_estimate=_row_int(row, "exit_system_estimate", context),
        threshold=_row_int(row, "exit_threshold", context),
        requested=_row_bool(row, "exit_requested", context),
        reason=_row_enum(ExitDecisionReason, row, "exit_reason", context),
    )


def _load_bid_plan(row: sqlite3.Row) -> FinalBidPlan | None:
    context: str = "game_rounds 最终出价计划"
    remaining: tuple[str, ...] = (
        "bid_plan_assets",
        "bid_plan_final_bid",
        "bid_plan_allowed",
        "bid_plan_clamped_by_assets",
        "bid_plan_rejection",
    )
    if _is_null(row, "bid_plan_original_bid"):
        _ensure_null_columns(row, remaining, context)
        return None
    return FinalBidPlan(
        round_no=_row_int(row, "round_no", context),
        original_bid=_row_int(row, "bid_plan_original_bid", context),
        assets=_row_int(row, "bid_plan_assets", context),
        final_bid=_row_int(row, "bid_plan_final_bid", context),
        allowed=_row_bool(row, "bid_plan_allowed", context),
        clamped_by_assets=_row_bool(row, "bid_plan_clamped_by_assets", context),
        rejection=_row_optional_enum(
            BidGateRejection, row, "bid_plan_rejection", context
        ),
    )
