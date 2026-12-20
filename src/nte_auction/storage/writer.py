"""``GameRecord`` → SQLite 行的纯映射与整局写入/淘汰。

本模块不做事务控制：调用方必须在同一事务里调用 ``insert_game`` 与
``prune_games``。所有行参数统一编码为 ``str | None``，列亲和性负责数值转换。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import replace

from nte_auction.domain.actions import ActionRecord
from nte_auction.domain.config import ConditionRule, InstrumentPolicy, RunConfig
from nte_auction.domain.decisions import ConditionEvaluation
from nte_auction.domain.enums import BoxType, InstrumentBranch
from nte_auction.domain.observations import SettlementObservation
from nte_auction.domain.provenance import RunProvenance
from nte_auction.domain.records import GameRecord
from nte_auction.models.catalog import CATALOG_SCHEMA_VERSION
from nte_auction.models.contracts import FieldBuff, MAX_ROUND
from nte_auction.models.geometry import GridPos, GridShape
from nte_auction.models.snapshot import ParameterKind
from nte_auction.models.valuation.contracts import (
    CellsAvg,
    GridItem,
    InfoObservation,
    TierAvg,
    TierCells,
    TierCount,
    TierSetCount,
    TierSum,
    TotalCells,
    TotalCount,
    ValueDistribution,
)

from .codecs import (
    InfoKind,
    encode_bool,
    encode_enum,
    encode_float,
    encode_int,
    encode_timestamp,
)

_SqlRow = dict[str, str | None]


def canonical_record(record: GameRecord) -> GameRecord:
    """返回规范化记录：正常结算局的最终真值网格按位置行优先排序。

    快照内 ``grid`` 的顺序保持不变（模型回放依赖原始观测顺序）；只有
    ``SettlementObservation.final_grid`` / 历史库 ``game_items`` 按 README 约定
    转成行优先。重复保存比较也先做同样规范化，保证首次写成功后重试可幂等成功。
    """
    if record.settlement is None:
        return record
    sorted_grid: tuple[GridItem, ...] = tuple(
        sorted(record.settlement.final_grid, key=_final_grid_sort_key)
    )
    if sorted_grid == record.settlement.final_grid:
        return record
    canonical_settlement: SettlementObservation = replace(
        record.settlement, final_grid=sorted_grid
    )
    return replace(record, settlement=canonical_settlement)


def insert_game(
    connection: sqlite3.Connection,
    record: GameRecord,
    *,
    catalog_schema_version: int = CATALOG_SCHEMA_VERSION,
) -> None:
    """把规范化后的整局记录写入各表；调用方持有事务与写锁。"""
    canonical: GameRecord = canonical_record(record)
    started_at: str = encode_timestamp(
        canonical.started_at, field_name="GameRecord.started_at"
    )
    finished_at: str = encode_timestamp(
        canonical.finished_at, field_name="GameRecord.finished_at"
    )
    box: BoxType | None = _game_box(canonical)
    buff: FieldBuff | None = _game_buff(canonical)
    settlement: SettlementObservation | None = canonical.settlement
    provenance: RunProvenance | None = canonical.config.provenance
    catalog_version: int = (
        provenance.catalog_schema_version if provenance is not None else catalog_schema_version
    )

    _insert_rows(
        connection,
        "games",
        [
            {
                "game_id": canonical.game_id,
                "run_id": canonical.run_id,
                "game_index": encode_int(canonical.game_index),
                "started_at": started_at,
                "finished_at": finished_at,
                "end_kind": encode_enum(canonical.end_kind),
                "result": (
                    encode_enum(canonical.result)
                    if canonical.result is not None
                    else None
                ),
                "winner_name": settlement.winner_name if settlement is not None else None,
                "deal_price": (
                    encode_int(settlement.deal_price) if settlement is not None else None
                ),
                "actual_value": (
                    encode_int(settlement.actual_value)
                    if settlement is not None
                    else None
                ),
                "profit_loss": (
                    encode_int(settlement.profit_loss) if settlement is not None else None
                ),
                "bonus": (
                    encode_int(settlement.bonus) if settlement is not None else None
                ),
                "box": encode_enum(box) if box is not None else None,
                "buff": encode_enum(buff) if buff is not None else None,
                "catalog_schema_version": encode_int(catalog_version),
            }
        ],
    )
    _write_config(connection, canonical.game_id, canonical.config)
    _write_provenance(connection, canonical.game_id, provenance)
    _write_rounds(connection, canonical)
    _write_final_grid(connection, canonical)


def prune_games(connection: sqlite3.Connection, retention_limit: int) -> int:
    """按完成时间保留最新 ``retention_limit`` 局，返回被删除的局数。"""
    cursor: sqlite3.Cursor = connection.execute(
        "DELETE FROM games WHERE id IN ("
        "SELECT id FROM games ORDER BY finished_at DESC, id DESC "
        "LIMIT -1 OFFSET CAST(? AS INTEGER)"
        ")",
        (encode_int(retention_limit),),
    )
    return cursor.rowcount if cursor.rowcount > 0 else 0


def _write_config(
    connection: sqlite3.Connection, game_id: str, config: RunConfig
) -> None:
    policy_rows: list[_SqlRow] = []
    instrument_rows: list[_SqlRow] = []
    condition_rows: list[_SqlRow] = []
    shape_rows: list[_SqlRow] = []
    quality_rows: list[_SqlRow] = []

    for round_no in range(1, MAX_ROUND + 1):
        policy: InstrumentPolicy = config.round_instrument_policies[round_no - 1]
        threshold: int = config.round_exit_thresholds[round_no - 1]
        policy_rows.append(
            {
                "game_id": game_id,
                "round_no": encode_int(round_no),
                "exit_threshold": encode_int(threshold),
                "instrument_mode": encode_enum(policy.mode),
                "condition_combinator": encode_enum(policy.combinator),
            }
        )
        for seq, instrument in enumerate(policy.primary_order):
            instrument_rows.append(
                {
                    "game_id": game_id,
                    "round_no": encode_int(round_no),
                    "branch": encode_enum(InstrumentBranch.PRIMARY),
                    "seq": encode_int(seq),
                    "instrument_id": encode_enum(instrument),
                }
            )
        for seq, instrument in enumerate(policy.fallback_order):
            instrument_rows.append(
                {
                    "game_id": game_id,
                    "round_no": encode_int(round_no),
                    "branch": encode_enum(InstrumentBranch.FALLBACK),
                    "seq": encode_int(seq),
                    "instrument_id": encode_enum(instrument),
                }
            )
        for rule_index, condition in enumerate(policy.conditions):
            condition_rows.append(_condition_row(game_id, round_no, rule_index, condition))
            for seq, shape in enumerate(condition.shapes):
                shape_rows.append(
                    {
                        "game_id": game_id,
                        "round_no": encode_int(round_no),
                        "rule_index": encode_int(rule_index),
                        "seq": encode_int(seq),
                        "rows": encode_int(shape.rows),
                        "cols": encode_int(shape.cols),
                    }
                )
            for seq, quality in enumerate(condition.qualities):
                quality_rows.append(
                    {
                        "game_id": game_id,
                        "round_no": encode_int(round_no),
                        "rule_index": encode_int(rule_index),
                        "seq": encode_int(seq),
                        "quality": encode_enum(quality),
                    }
                )

    adjustments: list[_SqlRow] = []
    for item_id, adjustment in sorted(
        config.budget_rule.special_item_budget_adjustments.items()
    ):
        adjustments.append(
            {
                "game_id": game_id,
                "item_id": encode_int(item_id),
                "adjustment": encode_int(adjustment),
            }
        )

    _insert_rows(
        connection,
        "game_config",
        [
            {
                "game_id": game_id,
                "venue": encode_enum(config.venue),
                "assistant": encode_enum(config.assistant),
                "instrument_group": encode_enum(config.instrument_group),
                "valuation_model_id": config.valuation_model_id,
                "valuation_config": config.valuation_config,
                "bidding_model_id": config.bidding_model_id,
                "exit_strategy": encode_enum(config.exit_strategy),
                "report_check_enabled": encode_bool(config.report_check_enabled),
                "required_min_assets": encode_int(config.required_min_assets),
                "max_games": encode_int(config.max_games),
                "budget_ratio": encode_float(config.budget_rule.budget_ratio),
                "budget_offset": encode_int(config.budget_rule.budget_offset),
                "poll_interval_seconds": encode_float(config.timing.poll_interval_seconds),
                "observation_timeout_seconds": encode_float(
                    config.timing.observation_timeout_seconds
                ),
                "action_timeout_seconds": encode_float(
                    config.timing.action_timeout_seconds
                ),
                "result_timeout_seconds": encode_float(
                    config.timing.result_timeout_seconds
                ),
                "round_time_budget_seconds": encode_float(
                    config.timing.round_time_budget_seconds
                ),
                "bid_reserve_seconds": encode_float(config.timing.bid_reserve_seconds),
                "instrument_apply_budget_seconds": encode_float(
                    config.timing.instrument_apply_budget_seconds
                ),
                "report_check_budget_seconds": encode_float(
                    config.timing.report_check_budget_seconds
                ),
                "setup_max_attempts": encode_int(config.timing.setup_max_attempts),
                "amount_entry_max_attempts": encode_int(
                    config.timing.amount_entry_max_attempts
                ),
                "save_max_attempts": encode_int(config.timing.save_max_attempts),
            }
        ],
    )
    _insert_rows(connection, "config_rounds", policy_rows)
    _insert_rows(connection, "config_policy_instruments", instrument_rows)
    _insert_rows(connection, "config_conditions", condition_rows)
    _insert_rows(connection, "config_condition_shapes", shape_rows)
    _insert_rows(connection, "config_condition_qualities", quality_rows)
    _insert_rows(connection, "config_budget_adjustments", adjustments)


def _condition_row(
    game_id: str, round_no: int, rule_index: int, condition: ConditionRule
) -> _SqlRow:
    return {
        "game_id": game_id,
        "round_no": encode_int(round_no),
        "rule_index": encode_int(rule_index),
        "kind": encode_enum(condition.kind),
        "enabled": encode_bool(condition.enabled),
        "box": encode_enum(condition.box) if condition.box is not None else None,
        "buff": encode_enum(condition.buff) if condition.buff is not None else None,
        "threshold": encode_int(condition.threshold),
    }


def _write_provenance(
    connection: sqlite3.Connection,
    game_id: str,
    provenance: RunProvenance | None,
) -> None:
    if provenance is None:
        return
    _insert_rows(
        connection,
        "game_provenance",
        [
            {
                "game_id": game_id,
                "app_version": provenance.app_version,
                "catalog_schema_version": encode_int(
                    provenance.catalog_schema_version
                ),
                "catalog_digest": provenance.catalog_digest,
                "weights_digest": provenance.weights_digest,
                "calibration_version": provenance.calibration_version,
                "layout_version": provenance.layout_version,
            }
        ],
    )
    snapshot_rows: list[_SqlRow] = []
    parameter_rows: list[_SqlRow] = []
    item_rows: list[_SqlRow] = []
    for role, snapshot in (
        ("valuation", provenance.valuation_model),
        ("bidding", provenance.bidding_model),
    ):
        snapshot_rows.append(
            {
                "game_id": game_id,
                "role": role,
                "model_id": snapshot.model_id,
                "config_name": snapshot.config_name,
            }
        )
        for param_seq, parameter in enumerate(snapshot.parameters):
            row: _SqlRow = {
                "game_id": game_id,
                "role": role,
                "seq": encode_int(param_seq),
                "name": parameter.name,
                "kind": encode_enum(parameter.kind),
                "int_value": None,
                "float_value": None,
                "bool_value": None,
                "string_value": None,
            }
            if parameter.kind is ParameterKind.INT:
                row["int_value"] = encode_int(parameter.int_value)
            elif parameter.kind is ParameterKind.FLOAT:
                row["float_value"] = encode_float(parameter.float_value)
            elif parameter.kind is ParameterKind.BOOL:
                row["bool_value"] = encode_bool(parameter.bool_value)
            elif parameter.kind is ParameterKind.STRING:
                row["string_value"] = parameter.string_value
            elif parameter.kind is ParameterKind.INT_TUPLE:
                for item_seq, item_value in enumerate(parameter.int_values):
                    item_rows.append(
                        {
                            "game_id": game_id,
                            "role": role,
                            "param_seq": encode_int(param_seq),
                            "seq": encode_int(item_seq),
                            "int_value": encode_int(item_value),
                            "float_value": None,
                        }
                    )
            elif parameter.kind is ParameterKind.FLOAT_TUPLE:
                for item_seq, item_value in enumerate(parameter.float_values):
                    item_rows.append(
                        {
                            "game_id": game_id,
                            "role": role,
                            "param_seq": encode_int(param_seq),
                            "seq": encode_int(item_seq),
                            "int_value": None,
                            "float_value": encode_float(item_value),
                        }
                    )
            else:
                raise ValueError(f"不支持的模型参数类型：{parameter.kind!r}")
            parameter_rows.append(row)
    _insert_rows(connection, "game_model_snapshots", snapshot_rows)
    _insert_rows(connection, "game_model_parameters", parameter_rows)
    _insert_rows(connection, "game_model_parameter_items", item_rows)


def _write_rounds(connection: sqlite3.Connection, record: GameRecord) -> None:
    round_rows: list[_SqlRow] = []
    evaluation_rows: list[_SqlRow] = []
    outcome_rows: list[_SqlRow] = []
    action_rows: list[_SqlRow] = []
    report_level_rows: list[_SqlRow] = []
    report_exited_rows: list[_SqlRow] = []
    grid_rows: list[_SqlRow] = []
    info_rows: list[_SqlRow] = []
    info_quality_rows: list[_SqlRow] = []
    player_rows: list[_SqlRow] = []
    history_rows: list[_SqlRow] = []

    for round_record in record.rounds:
        round_no: int = round_record.round_no
        snapshot = round_record.final_snapshot
        round_row: _SqlRow = {
            "game_id": record.game_id,
            "round_no": encode_int(round_no),
            "venue": encode_enum(snapshot.venue),
            "assistant": encode_enum(snapshot.assistant),
            "box": encode_enum(snapshot.box) if snapshot.box is not None else None,
            "buff": encode_enum(snapshot.buff) if snapshot.buff is not None else None,
            "system_estimate": encode_int(snapshot.system_estimate),
            "assets": encode_int(snapshot.assets),
            "used_instrument_this_round": (
                encode_enum(snapshot.used_instrument_this_round)
                if snapshot.used_instrument_this_round is not None
                else None
            ),
            "outcome": encode_enum(round_record.outcome),
            "decision_mode": encode_enum(round_record.instrument_decision.mode),
            "decision_branch": encode_enum(round_record.instrument_decision.branch),
            "decision_chosen": (
                encode_enum(round_record.instrument_decision.chosen)
                if round_record.instrument_decision.chosen is not None
                else None
            ),
            "decision_skip_reason": (
                encode_enum(round_record.instrument_decision.skip_reason)
                if round_record.instrument_decision.skip_reason is not None
                else None
            ),
            "instrument_skip_reason": (
                encode_enum(round_record.instrument_skip_reason)
                if round_record.instrument_skip_reason is not None
                else None
            ),
            "valuation_price_estimate": None,
            "valuation_distribution_mean": None,
            "valuation_p10": None,
            "valuation_p25": None,
            "valuation_p50": None,
            "valuation_p75": None,
            "valuation_p90": None,
            "valuation_point_method": None,
            "valuation_config_name": None,
            "valuation_known_value": None,
            "valuation_unknown_expected_value": None,
            "valuation_reliability": None,
            "report_performed": None,
            "report_skip_reason": None,
            "bidding_bid_decision": None,
            "bidding_suggest_exit": None,
            "bidding_intent": None,
            "exit_strategy": None,
            "exit_suggest_exit": None,
            "exit_system_estimate": None,
            "exit_threshold": None,
            "exit_requested": None,
            "exit_reason": None,
            "bid_plan_original_bid": None,
            "bid_plan_assets": None,
            "bid_plan_final_bid": None,
            "bid_plan_allowed": None,
            "bid_plan_clamped_by_assets": None,
            "bid_plan_rejection": None,
        }

        if round_record.valuation is not None:
            valuation = round_record.valuation
            distribution: ValueDistribution = valuation.distribution
            round_row.update(
                {
                    "valuation_price_estimate": encode_int(valuation.price_estimate),
                    "valuation_distribution_mean": encode_int(distribution.mean),
                    "valuation_p10": encode_int(distribution.p10),
                    "valuation_p25": encode_int(distribution.p25),
                    "valuation_p50": encode_int(distribution.p50),
                    "valuation_p75": encode_int(distribution.p75),
                    "valuation_p90": encode_int(distribution.p90),
                    "valuation_point_method": valuation.point_method,
                    "valuation_config_name": valuation.config_name,
                    "valuation_known_value": encode_int(valuation.known_value),
                    "valuation_unknown_expected_value": encode_int(
                        valuation.unknown_expected_value
                    ),
                    "valuation_reliability": encode_enum(valuation.reliability),
                }
            )
        if round_record.report_check is not None:
            report_check = round_record.report_check
            round_row.update(
                {
                    "report_performed": encode_bool(report_check.performed),
                    "report_skip_reason": (
                        encode_enum(report_check.skip_reason)
                        if report_check.skip_reason is not None
                        else None
                    ),
                }
            )
            for seq, level in enumerate(report_check.levels):
                report_level_rows.append(
                    {
                        "game_id": record.game_id,
                        "round_no": encode_int(round_no),
                        "seq": encode_int(seq),
                        "player_index": encode_int(level.player_index),
                        "level": encode_int(level.level),
                    }
                )
            for seq, player_index in enumerate(report_check.newly_exited_player_indices):
                report_exited_rows.append(
                    {
                        "game_id": record.game_id,
                        "round_no": encode_int(round_no),
                        "seq": encode_int(seq),
                        "player_index": encode_int(player_index),
                    }
                )
        if round_record.bidding is not None:
            round_row.update(
                {
                    "bidding_bid_decision": encode_int(
                        round_record.bidding.bid_decision
                    ),
                    "bidding_suggest_exit": encode_bool(
                        round_record.bidding.suggest_exit
                    ),
                    "bidding_intent": encode_enum(round_record.bidding.intent),
                }
            )
        if round_record.exit_decision is not None:
            exit_decision = round_record.exit_decision
            round_row.update(
                {
                    "exit_strategy": encode_enum(exit_decision.strategy),
                    "exit_suggest_exit": encode_bool(exit_decision.suggest_exit),
                    "exit_system_estimate": encode_int(exit_decision.system_estimate),
                    "exit_threshold": encode_int(exit_decision.threshold),
                    "exit_requested": encode_bool(exit_decision.requested),
                    "exit_reason": encode_enum(exit_decision.reason),
                }
            )
        if round_record.final_bid_plan is not None:
            plan = round_record.final_bid_plan
            round_row.update(
                {
                    "bid_plan_original_bid": encode_int(plan.original_bid),
                    "bid_plan_assets": encode_int(plan.assets),
                    "bid_plan_final_bid": encode_int(plan.final_bid),
                    "bid_plan_allowed": encode_bool(plan.allowed),
                    "bid_plan_clamped_by_assets": encode_bool(plan.clamped_by_assets),
                    "bid_plan_rejection": (
                        encode_enum(plan.rejection)
                        if plan.rejection is not None
                        else None
                    ),
                }
            )

        round_rows.append(round_row)

        if round_record.condition_evaluation is not None:
            _append_condition_evaluation(
                record.game_id,
                round_no,
                "record",
                round_record.condition_evaluation,
                evaluation_rows,
                outcome_rows,
            )
        instrument_conditions = round_record.instrument_decision.conditions
        if instrument_conditions is not None:
            _append_condition_evaluation(
                record.game_id,
                round_no,
                "instrument",
                instrument_conditions,
                evaluation_rows,
                outcome_rows,
            )

        if round_record.instrument_action is not None:
            action_rows.append(
                _action_row(
                    record.game_id,
                    round_no,
                    "instrument",
                    0,
                    round_record.instrument_action,
                )
            )
        for seq, action in enumerate(round_record.exit_actions):
            action_rows.append(
                _action_row(record.game_id, round_no, "exit", seq, action)
            )
        for seq, action in enumerate(round_record.bid_actions):
            action_rows.append(_action_row(record.game_id, round_no, "bid", seq, action))

        for seq, item in enumerate(snapshot.grid):
            grid_row: _SqlRow = {
                "game_id": record.game_id,
                "round_no": encode_int(round_no),
                "seq": encode_int(seq),
            }
            grid_row.update(_grid_values(item))
            grid_rows.append(grid_row)

        for seq, info in enumerate(snapshot.infos):
            info_row: _SqlRow = {
                "game_id": record.game_id,
                "round_no": encode_int(round_no),
                "seq": encode_int(seq),
            }
            info_row.update(_info_values(info))
            info_rows.append(info_row)
            if isinstance(info, TierSetCount):
                for quality_seq, quality in enumerate(info.qualities):
                    info_quality_rows.append(
                        {
                            "game_id": record.game_id,
                            "round_no": encode_int(round_no),
                            "info_seq": encode_int(seq),
                            "seq": encode_int(quality_seq),
                            "quality": encode_enum(quality),
                        }
                    )

        for player_index, player in enumerate(snapshot.players):
            player_rows.append(
                {
                    "game_id": record.game_id,
                    "round_no": encode_int(round_no),
                    "player_index": encode_int(player_index),
                    "name": player.name,
                    "assistant": encode_enum(player.assistant),
                    "is_myself": encode_bool(player.is_myself),
                    "has_exited": encode_bool(player.has_exited),
                }
            )
            for history_round in range(1, MAX_ROUND + 1):
                history_rows.append(
                    {
                        "game_id": record.game_id,
                        "round_no": encode_int(round_no),
                        "player_index": encode_int(player_index),
                        "history_round": encode_int(history_round),
                        "bidding_value": encode_int(
                            player.bidding_history[history_round - 1]
                        ),
                        "instrument_value": encode_int(
                            player.instrument_history[history_round - 1]
                        ),
                    }
                )

    # 父表先于子表；game_items 最后写，便于事务回滚测试覆盖已写入的所有子表。
    _insert_rows(connection, "game_rounds", round_rows)
    _insert_rows(connection, "round_condition_evaluations", evaluation_rows)
    _insert_rows(connection, "round_condition_outcomes", outcome_rows)
    _insert_rows(connection, "round_actions", action_rows)
    _insert_rows(connection, "round_report_levels", report_level_rows)
    _insert_rows(connection, "round_report_newly_exited", report_exited_rows)
    _insert_rows(connection, "round_grid_items", grid_rows)
    _insert_rows(connection, "round_infos", info_rows)
    _insert_rows(connection, "round_info_qualities", info_quality_rows)
    _insert_rows(connection, "round_players", player_rows)
    _insert_rows(connection, "round_player_histories", history_rows)


def _append_condition_evaluation(
    game_id: str,
    round_no: int,
    owner: str,
    evaluation: ConditionEvaluation,
    evaluation_rows: list[_SqlRow],
    outcome_rows: list[_SqlRow],
) -> None:
    evaluation_rows.append(
        {
            "game_id": game_id,
            "round_no": encode_int(round_no),
            "owner": owner,
            "previous_round": encode_int(evaluation.previous_round),
            "combinator": encode_enum(evaluation.combinator),
            "satisfied": encode_bool(evaluation.satisfied),
            "total_cells": encode_int(evaluation.total_cells),
            "total_cells_precise": encode_bool(evaluation.total_cells_precise),
        }
    )
    for seq, outcome in enumerate(evaluation.outcomes):
        outcome_rows.append(
            {
                "game_id": game_id,
                "round_no": encode_int(round_no),
                "owner": owner,
                "seq": encode_int(seq),
                "rule_index": encode_int(outcome.rule_index),
                "kind": encode_enum(outcome.kind),
                "enabled": encode_bool(outcome.enabled),
                "satisfied": encode_bool(outcome.satisfied),
            }
        )


def _action_row(
    game_id: str,
    round_no: int,
    category: str,
    seq: int,
    action: ActionRecord,
) -> _SqlRow:
    receipt = action.receipt
    return {
        "game_id": game_id,
        "round_no": encode_int(round_no),
        "category": category,
        "seq": encode_int(seq),
        "attempt_id": receipt.attempt_id,
        "action_kind": encode_enum(receipt.action),
        "target": receipt.target,
        "receipt_round_no": encode_int(receipt.round_no),
        "dispatch_status": encode_enum(receipt.dispatch_status),
        "sent_at": encode_float(receipt.sent_at),
        "error": receipt.error,
        "ledger_status": (
            encode_enum(action.ledger_status)
            if action.ledger_status is not None
            else None
        ),
        "effect_confirmed": encode_bool(action.effect_confirmed),
    }


def _grid_values(item: GridItem) -> _SqlRow:
    pos: GridPos | None = item.pos
    display: GridPos | None = item.display
    shape: GridShape | None = item.shape
    return {
        "pos_row": encode_int(pos.row) if pos is not None else None,
        "pos_col": encode_int(pos.col) if pos is not None else None,
        "display_row": encode_int(display.row) if display is not None else None,
        "display_col": encode_int(display.col) if display is not None else None,
        "item_id": encode_int(item.item_id),
        "value": encode_int(item.value),
        "quality": encode_enum(item.quality),
        "item_type": encode_enum(item.item_type),
        "shape_rows": encode_int(shape.rows) if shape is not None else None,
        "shape_cols": encode_int(shape.cols) if shape is not None else None,
    }


def _info_values(info: InfoObservation) -> _SqlRow:
    values: _SqlRow = {
        "kind": "",
        "is_public": encode_bool(info.is_public),
        "n": None,
        "value": None,
        "cells": None,
        "quality": None,
    }
    if isinstance(info, TotalCount):
        values["kind"] = encode_enum(InfoKind.TOTAL_COUNT)
        values["n"] = encode_int(info.n)
    elif isinstance(info, TierCount):
        values["kind"] = encode_enum(InfoKind.TIER_COUNT)
        values["n"] = encode_int(info.n)
        values["quality"] = encode_enum(info.quality)
    elif isinstance(info, TierSetCount):
        values["kind"] = encode_enum(InfoKind.TIER_SET_COUNT)
        values["n"] = encode_int(info.n)
    elif isinstance(info, TotalCells):
        values["kind"] = encode_enum(InfoKind.TOTAL_CELLS)
        values["n"] = encode_int(info.n)
    elif isinstance(info, TierCells):
        values["kind"] = encode_enum(InfoKind.TIER_CELLS)
        values["n"] = encode_int(info.n)
        values["quality"] = encode_enum(info.quality)
    elif isinstance(info, TierSum):
        values["kind"] = encode_enum(InfoKind.TIER_SUM)
        values["value"] = encode_int(info.value)
        values["quality"] = encode_enum(info.quality)
    elif isinstance(info, TierAvg):
        values["kind"] = encode_enum(InfoKind.TIER_AVG)
        values["value"] = encode_int(info.value)
        values["quality"] = encode_enum(info.quality)
    elif isinstance(info, CellsAvg):
        values["kind"] = encode_enum(InfoKind.CELLS_AVG)
        values["cells"] = encode_int(info.cells)
        values["value"] = encode_int(info.value)
    else:
        raise ValueError(f"不支持的情报类型：{type(info).__name__}")
    return values


def _write_final_grid(connection: sqlite3.Connection, record: GameRecord) -> None:
    if record.settlement is None:
        return
    rows: list[_SqlRow] = []
    for seq, item in enumerate(record.settlement.final_grid):
        row: _SqlRow = {"game_id": record.game_id, "seq": encode_int(seq)}
        row.update(_grid_values(item))
        rows.append(row)
    _insert_rows(connection, "game_items", rows)


def _game_box(record: GameRecord) -> BoxType | None:
    """整局箱型：取各回合最终快照中首个非 None 值；各回合原值仍原样保留。

    ``RoundObservation.box`` 允许缺失；同一局各回合若出现不同非 None 值，
    schema 不额外拒绝（领域对象也未禁止），列表筛选以首值表示该局。
    """
    for round_record in record.rounds:
        box: BoxType | None = round_record.final_snapshot.box
        if box is not None:
            return box
    return None


def _game_buff(record: GameRecord) -> FieldBuff | None:
    for round_record in record.rounds:
        buff: FieldBuff | None = round_record.final_snapshot.buff
        if buff is not None:
            return buff
    return None


def _final_grid_sort_key(item: GridItem) -> tuple[int, int, int]:
    if item.pos is not None:
        return (item.pos.row, item.pos.col, 0)
    display: GridPos | None = item.display
    if display is None:
        raise ValueError("GridItem 既无 pos 也无 display，无法按行优先排序")
    return (display.row, display.col, 1)


def _insert_rows(
    connection: sqlite3.Connection,
    table: str,
    rows: Sequence[_SqlRow],
) -> None:
    if not rows:
        return
    columns: tuple[str, ...] = tuple(rows[0].keys())
    for row in rows[1:]:
        if tuple(row.keys()) != columns:
            raise RuntimeError(f"{table} 各行字段不一致")
    column_sql: str = ", ".join(columns)
    placeholder_sql: str = ", ".join(f":{column}" for column in columns)
    statement: str = f"INSERT INTO {table} ({column_sql}) VALUES ({placeholder_sql})"
    connection.executemany(statement, rows)
