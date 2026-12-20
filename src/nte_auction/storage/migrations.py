"""SQLite schema 版本与迁移。

版本唯一来源是 ``PRAGMA user_version``；每个迁移的 DDL 与版本号写入在同一个
``BEGIN IMMEDIATE`` 事务中，失败整批回滚。当前只有初始 schema v1。

数据模型与 ``GameRecord`` 一一对应并规范化：
- ``games`` / ``game_config*``：整局摘要、配置快照与每回合道具策略；
- ``game_rounds``：每回合最终累计快照头、道具/估价/举报/退出/出价决策；
- ``round_grid_items`` / ``round_infos*`` / ``round_players*``：累计网格、情报、玩家；
- ``round_actions`` / ``round_condition_*`` / ``round_report_*``：动作回执与判定证据；
- ``game_items``：正常结算局的最终真值网格（行优先有序）。

所有子表均 ``ON DELETE CASCADE``；删除 ``games`` 一行即清理整局。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from .errors import SchemaVersionError


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    statements: tuple[str, ...]


_V1_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE games (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        game_id TEXT NOT NULL UNIQUE,
        run_id TEXT NOT NULL,
        game_index INTEGER NOT NULL CHECK (game_index >= 1),
        started_at TEXT NOT NULL,
        finished_at TEXT NOT NULL,
        end_kind TEXT NOT NULL CHECK (end_kind IN ('settled', 'exited')),
        result TEXT CHECK (result IS NULL OR result IN ('self_won', 'other_won', 'no_sale')),
        winner_name TEXT,
        deal_price INTEGER CHECK (deal_price IS NULL OR deal_price >= 0),
        actual_value INTEGER CHECK (actual_value IS NULL OR actual_value >= 0),
        profit_loss INTEGER,
        bonus INTEGER CHECK (bonus IS NULL OR bonus >= 0),
        box TEXT,
        buff TEXT,
        catalog_schema_version INTEGER NOT NULL CHECK (catalog_schema_version >= 1),
        CHECK (
            (end_kind = 'settled'
                AND result IS NOT NULL
                AND winner_name IS NOT NULL
                AND deal_price IS NOT NULL
                AND actual_value IS NOT NULL
                AND profit_loss IS NOT NULL
                AND bonus IS NOT NULL)
            OR
            (end_kind = 'exited'
                AND result IS NULL
                AND winner_name IS NULL
                AND deal_price IS NULL
                AND actual_value IS NULL
                AND profit_loss IS NULL
                AND bonus IS NULL)
        ),
        CHECK (finished_at >= started_at),
        CHECK (result IS NULL OR result != 'no_sale' OR winner_name = ''),
        CHECK (result IS NULL OR result = 'no_sale' OR length(winner_name) > 0)
    )
    """,
    """
    CREATE TABLE game_config (
        game_id TEXT PRIMARY KEY REFERENCES games(game_id) ON DELETE CASCADE,
        venue TEXT NOT NULL,
        assistant TEXT NOT NULL,
        instrument_group TEXT NOT NULL,
        valuation_model_id TEXT NOT NULL,
        valuation_config TEXT NOT NULL,
        bidding_model_id TEXT NOT NULL,
        exit_strategy TEXT NOT NULL,
        report_check_enabled INTEGER NOT NULL CHECK (report_check_enabled IN (0, 1)),
        required_min_assets INTEGER NOT NULL CHECK (required_min_assets >= 0),
        max_games INTEGER NOT NULL CHECK (max_games >= 0),
        budget_ratio TEXT NOT NULL,
        budget_offset INTEGER NOT NULL,
        poll_interval_seconds TEXT NOT NULL,
        observation_timeout_seconds TEXT NOT NULL,
        action_timeout_seconds TEXT NOT NULL,
        result_timeout_seconds TEXT NOT NULL,
        round_time_budget_seconds TEXT NOT NULL,
        bid_reserve_seconds TEXT NOT NULL,
        instrument_apply_budget_seconds TEXT NOT NULL,
        report_check_budget_seconds TEXT NOT NULL,
        setup_max_attempts INTEGER NOT NULL CHECK (setup_max_attempts >= 1),
        amount_entry_max_attempts INTEGER NOT NULL CHECK (amount_entry_max_attempts >= 1),
        save_max_attempts INTEGER NOT NULL CHECK (save_max_attempts >= 1)
    )
    """,
    """
    CREATE TABLE config_rounds (
        game_id TEXT NOT NULL REFERENCES games(game_id) ON DELETE CASCADE,
        round_no INTEGER NOT NULL CHECK (round_no BETWEEN 1 AND 6),
        exit_threshold INTEGER NOT NULL CHECK (exit_threshold >= 0),
        instrument_mode TEXT NOT NULL,
        condition_combinator TEXT NOT NULL,
        PRIMARY KEY (game_id, round_no)
    )
    """,
    """
    CREATE TABLE config_policy_instruments (
        game_id TEXT NOT NULL,
        round_no INTEGER NOT NULL,
        branch TEXT NOT NULL CHECK (branch IN ('primary', 'fallback')),
        seq INTEGER NOT NULL CHECK (seq >= 0),
        instrument_id TEXT NOT NULL,
        PRIMARY KEY (game_id, round_no, branch, seq),
        FOREIGN KEY (game_id, round_no)
            REFERENCES config_rounds(game_id, round_no) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE config_conditions (
        game_id TEXT NOT NULL,
        round_no INTEGER NOT NULL,
        rule_index INTEGER NOT NULL CHECK (rule_index >= 0),
        kind TEXT NOT NULL,
        enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
        box TEXT,
        buff TEXT,
        threshold INTEGER NOT NULL CHECK (threshold >= 0),
        PRIMARY KEY (game_id, round_no, rule_index),
        FOREIGN KEY (game_id, round_no)
            REFERENCES config_rounds(game_id, round_no) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE config_condition_shapes (
        game_id TEXT NOT NULL,
        round_no INTEGER NOT NULL,
        rule_index INTEGER NOT NULL,
        seq INTEGER NOT NULL CHECK (seq >= 0),
        rows INTEGER NOT NULL CHECK (rows BETWEEN 1 AND 5),
        cols INTEGER NOT NULL CHECK (cols BETWEEN 1 AND 5),
        PRIMARY KEY (game_id, round_no, rule_index, seq),
        FOREIGN KEY (game_id, round_no, rule_index)
            REFERENCES config_conditions(game_id, round_no, rule_index) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE config_condition_qualities (
        game_id TEXT NOT NULL,
        round_no INTEGER NOT NULL,
        rule_index INTEGER NOT NULL,
        seq INTEGER NOT NULL CHECK (seq >= 0),
        quality TEXT NOT NULL,
        PRIMARY KEY (game_id, round_no, rule_index, seq),
        FOREIGN KEY (game_id, round_no, rule_index)
            REFERENCES config_conditions(game_id, round_no, rule_index) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE config_budget_adjustments (
        game_id TEXT NOT NULL REFERENCES games(game_id) ON DELETE CASCADE,
        item_id INTEGER NOT NULL CHECK (item_id >= 1),
        adjustment INTEGER NOT NULL,
        PRIMARY KEY (game_id, item_id)
    )
    """,
    """
    CREATE TABLE game_provenance (
        game_id TEXT PRIMARY KEY REFERENCES games(game_id) ON DELETE CASCADE,
        app_version TEXT NOT NULL,
        catalog_schema_version INTEGER NOT NULL CHECK (catalog_schema_version >= 1),
        catalog_digest TEXT NOT NULL,
        weights_digest TEXT NOT NULL,
        calibration_version TEXT NOT NULL,
        layout_version TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE game_model_snapshots (
        game_id TEXT NOT NULL REFERENCES games(game_id) ON DELETE CASCADE,
        role TEXT NOT NULL CHECK (role IN ('valuation', 'bidding')),
        model_id TEXT NOT NULL,
        config_name TEXT NOT NULL,
        PRIMARY KEY (game_id, role)
    )
    """,
    """
    CREATE TABLE game_model_parameters (
        game_id TEXT NOT NULL,
        role TEXT NOT NULL,
        seq INTEGER NOT NULL CHECK (seq >= 0),
        name TEXT NOT NULL,
        kind TEXT NOT NULL,
        int_value INTEGER,
        float_value TEXT,
        bool_value INTEGER CHECK (bool_value IS NULL OR bool_value IN (0, 1)),
        string_value TEXT,
        PRIMARY KEY (game_id, role, seq),
        FOREIGN KEY (game_id, role)
            REFERENCES game_model_snapshots(game_id, role) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE game_model_parameter_items (
        game_id TEXT NOT NULL,
        role TEXT NOT NULL,
        param_seq INTEGER NOT NULL CHECK (param_seq >= 0),
        seq INTEGER NOT NULL CHECK (seq >= 0),
        int_value INTEGER,
        float_value TEXT,
        PRIMARY KEY (game_id, role, param_seq, seq),
        FOREIGN KEY (game_id, role, param_seq)
            REFERENCES game_model_parameters(game_id, role, seq) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE game_rounds (
        game_id TEXT NOT NULL REFERENCES games(game_id) ON DELETE CASCADE,
        round_no INTEGER NOT NULL CHECK (round_no BETWEEN 1 AND 6),
        venue TEXT NOT NULL,
        assistant TEXT NOT NULL,
        box TEXT,
        buff TEXT,
        system_estimate INTEGER NOT NULL CHECK (system_estimate >= 0),
        assets INTEGER NOT NULL CHECK (assets >= 0),
        used_instrument_this_round TEXT,
        outcome TEXT NOT NULL,
        decision_mode TEXT NOT NULL,
        decision_branch TEXT NOT NULL,
        decision_chosen TEXT,
        decision_skip_reason TEXT,
        instrument_skip_reason TEXT,
        valuation_price_estimate INTEGER,
        valuation_distribution_mean INTEGER,
        valuation_p10 INTEGER,
        valuation_p25 INTEGER,
        valuation_p50 INTEGER,
        valuation_p75 INTEGER,
        valuation_p90 INTEGER,
        valuation_point_method TEXT,
        valuation_config_name TEXT,
        valuation_known_value INTEGER,
        valuation_unknown_expected_value INTEGER,
        valuation_reliability TEXT,
        report_performed INTEGER CHECK (report_performed IS NULL OR report_performed IN (0, 1)),
        report_skip_reason TEXT,
        bidding_bid_decision INTEGER,
        bidding_suggest_exit INTEGER CHECK (bidding_suggest_exit IS NULL OR bidding_suggest_exit IN (0, 1)),
        bidding_intent TEXT,
        exit_strategy TEXT,
        exit_suggest_exit INTEGER CHECK (exit_suggest_exit IS NULL OR exit_suggest_exit IN (0, 1)),
        exit_system_estimate INTEGER,
        exit_threshold INTEGER,
        exit_requested INTEGER CHECK (exit_requested IS NULL OR exit_requested IN (0, 1)),
        exit_reason TEXT,
        bid_plan_original_bid INTEGER,
        bid_plan_assets INTEGER,
        bid_plan_final_bid INTEGER,
        bid_plan_allowed INTEGER CHECK (bid_plan_allowed IS NULL OR bid_plan_allowed IN (0, 1)),
        bid_plan_clamped_by_assets INTEGER CHECK (bid_plan_clamped_by_assets IS NULL OR bid_plan_clamped_by_assets IN (0, 1)),
        bid_plan_rejection TEXT,
        PRIMARY KEY (game_id, round_no)
    )
    """,
    """
    CREATE TABLE round_condition_evaluations (
        game_id TEXT NOT NULL,
        round_no INTEGER NOT NULL,
        owner TEXT NOT NULL CHECK (owner IN ('record', 'instrument')),
        previous_round INTEGER NOT NULL CHECK (previous_round BETWEEN 0 AND 6),
        combinator TEXT NOT NULL,
        satisfied INTEGER NOT NULL CHECK (satisfied IN (0, 1)),
        total_cells INTEGER NOT NULL CHECK (total_cells BETWEEN 0 AND 250),
        total_cells_precise INTEGER NOT NULL CHECK (total_cells_precise IN (0, 1)),
        PRIMARY KEY (game_id, round_no, owner),
        FOREIGN KEY (game_id, round_no)
            REFERENCES game_rounds(game_id, round_no) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE round_condition_outcomes (
        game_id TEXT NOT NULL,
        round_no INTEGER NOT NULL,
        owner TEXT NOT NULL,
        seq INTEGER NOT NULL CHECK (seq >= 0),
        rule_index INTEGER NOT NULL CHECK (rule_index >= 0),
        kind TEXT NOT NULL,
        enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
        satisfied INTEGER NOT NULL CHECK (satisfied IN (0, 1)),
        PRIMARY KEY (game_id, round_no, owner, seq),
        FOREIGN KEY (game_id, round_no, owner)
            REFERENCES round_condition_evaluations(game_id, round_no, owner) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE round_actions (
        game_id TEXT NOT NULL,
        round_no INTEGER NOT NULL,
        category TEXT NOT NULL CHECK (category IN ('instrument', 'exit', 'bid')),
        seq INTEGER NOT NULL CHECK (seq >= 0),
        attempt_id TEXT NOT NULL,
        action_kind TEXT NOT NULL,
        target TEXT NOT NULL,
        receipt_round_no INTEGER NOT NULL CHECK (receipt_round_no BETWEEN 0 AND 6),
        dispatch_status TEXT NOT NULL,
        sent_at TEXT NOT NULL,
        error TEXT,
        ledger_status TEXT,
        effect_confirmed INTEGER NOT NULL CHECK (effect_confirmed IN (0, 1)),
        PRIMARY KEY (game_id, round_no, category, seq),
        FOREIGN KEY (game_id, round_no)
            REFERENCES game_rounds(game_id, round_no) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE round_report_levels (
        game_id TEXT NOT NULL,
        round_no INTEGER NOT NULL,
        seq INTEGER NOT NULL CHECK (seq >= 0),
        player_index INTEGER NOT NULL CHECK (player_index BETWEEN 0 AND 3),
        level INTEGER NOT NULL CHECK (level >= 0),
        PRIMARY KEY (game_id, round_no, seq),
        FOREIGN KEY (game_id, round_no)
            REFERENCES game_rounds(game_id, round_no) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE round_report_newly_exited (
        game_id TEXT NOT NULL,
        round_no INTEGER NOT NULL,
        seq INTEGER NOT NULL CHECK (seq >= 0),
        player_index INTEGER NOT NULL CHECK (player_index BETWEEN 0 AND 3),
        PRIMARY KEY (game_id, round_no, seq),
        FOREIGN KEY (game_id, round_no)
            REFERENCES game_rounds(game_id, round_no) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE round_grid_items (
        game_id TEXT NOT NULL,
        round_no INTEGER NOT NULL,
        seq INTEGER NOT NULL CHECK (seq >= 0),
        pos_row INTEGER,
        pos_col INTEGER,
        display_row INTEGER,
        display_col INTEGER,
        item_id INTEGER NOT NULL CHECK (item_id >= 0),
        value INTEGER NOT NULL CHECK (value >= 0),
        quality TEXT NOT NULL,
        item_type TEXT NOT NULL,
        shape_rows INTEGER,
        shape_cols INTEGER,
        PRIMARY KEY (game_id, round_no, seq),
        FOREIGN KEY (game_id, round_no)
            REFERENCES game_rounds(game_id, round_no) ON DELETE CASCADE,
        CHECK ((pos_row IS NULL) = (pos_col IS NULL)),
        CHECK ((display_row IS NULL) = (display_col IS NULL)),
        CHECK ((shape_rows IS NULL) = (shape_cols IS NULL)),
        CHECK ((pos_row IS NULL) = (shape_rows IS NULL)),
        CHECK (pos_row IS NULL OR (pos_row BETWEEN 0 AND 24 AND pos_col BETWEEN 0 AND 9)),
        CHECK (display_row IS NULL OR (display_row BETWEEN 0 AND 24 AND display_col BETWEEN 0 AND 9)),
        CHECK (shape_rows IS NULL OR (shape_rows BETWEEN 1 AND 5 AND shape_cols BETWEEN 1 AND 5))
    )
    """,
    """
    CREATE TABLE round_infos (
        game_id TEXT NOT NULL,
        round_no INTEGER NOT NULL,
        seq INTEGER NOT NULL CHECK (seq >= 0),
        kind TEXT NOT NULL,
        is_public INTEGER NOT NULL CHECK (is_public IN (0, 1)),
        n INTEGER,
        value INTEGER,
        cells INTEGER,
        quality TEXT,
        PRIMARY KEY (game_id, round_no, seq),
        FOREIGN KEY (game_id, round_no)
            REFERENCES game_rounds(game_id, round_no) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE round_info_qualities (
        game_id TEXT NOT NULL,
        round_no INTEGER NOT NULL,
        info_seq INTEGER NOT NULL,
        seq INTEGER NOT NULL CHECK (seq >= 0),
        quality TEXT NOT NULL,
        PRIMARY KEY (game_id, round_no, info_seq, seq),
        FOREIGN KEY (game_id, round_no, info_seq)
            REFERENCES round_infos(game_id, round_no, seq) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE round_players (
        game_id TEXT NOT NULL,
        round_no INTEGER NOT NULL,
        player_index INTEGER NOT NULL CHECK (player_index BETWEEN 0 AND 3),
        name TEXT NOT NULL,
        assistant TEXT NOT NULL,
        is_myself INTEGER NOT NULL CHECK (is_myself IN (0, 1)),
        has_exited INTEGER NOT NULL CHECK (has_exited IN (0, 1)),
        PRIMARY KEY (game_id, round_no, player_index),
        FOREIGN KEY (game_id, round_no)
            REFERENCES game_rounds(game_id, round_no) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE round_player_histories (
        game_id TEXT NOT NULL,
        round_no INTEGER NOT NULL,
        player_index INTEGER NOT NULL,
        history_round INTEGER NOT NULL CHECK (history_round BETWEEN 1 AND 6),
        bidding_value INTEGER NOT NULL CHECK (bidding_value >= 0),
        instrument_value INTEGER NOT NULL CHECK (instrument_value >= 0),
        PRIMARY KEY (game_id, round_no, player_index, history_round),
        FOREIGN KEY (game_id, round_no, player_index)
            REFERENCES round_players(game_id, round_no, player_index) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE game_items (
        game_id TEXT NOT NULL REFERENCES games(game_id) ON DELETE CASCADE,
        seq INTEGER NOT NULL CHECK (seq >= 0),
        pos_row INTEGER,
        pos_col INTEGER,
        display_row INTEGER,
        display_col INTEGER,
        item_id INTEGER NOT NULL CHECK (item_id >= 0),
        value INTEGER NOT NULL CHECK (value >= 0),
        quality TEXT NOT NULL,
        item_type TEXT NOT NULL,
        shape_rows INTEGER,
        shape_cols INTEGER,
        PRIMARY KEY (game_id, seq),
        CHECK ((pos_row IS NULL) = (pos_col IS NULL)),
        CHECK ((display_row IS NULL) = (display_col IS NULL)),
        CHECK ((shape_rows IS NULL) = (shape_cols IS NULL)),
        CHECK ((pos_row IS NULL) = (shape_rows IS NULL)),
        CHECK (pos_row IS NULL OR (pos_row BETWEEN 0 AND 24 AND pos_col BETWEEN 0 AND 9)),
        CHECK (display_row IS NULL OR (display_row BETWEEN 0 AND 24 AND display_col BETWEEN 0 AND 9)),
        CHECK (shape_rows IS NULL OR (shape_rows BETWEEN 1 AND 5 AND shape_cols BETWEEN 1 AND 5))
    )
    """,
    "CREATE INDEX idx_games_finished ON games(finished_at DESC, id DESC)",
    "CREATE INDEX idx_games_outcome ON games(end_kind, result)",
    "CREATE INDEX idx_games_box ON games(box)",
    "CREATE INDEX idx_games_buff ON games(buff)",
    "CREATE INDEX idx_games_deal_price ON games(deal_price)",
    "CREATE INDEX idx_games_actual_value ON games(actual_value)",
    "CREATE INDEX idx_games_profit_loss ON games(profit_loss)",
    "CREATE INDEX idx_config_venue ON game_config(venue)",
    "CREATE INDEX idx_config_assistant ON game_config(assistant)",
    "CREATE INDEX idx_config_valuation_model ON game_config(valuation_model_id)",
    "CREATE INDEX idx_config_valuation_config ON game_config(valuation_config)",
    "CREATE INDEX idx_config_bidding_model ON game_config(bidding_model_id)",
)


MIGRATIONS: tuple[Migration, ...] = (
    Migration(
        version=1,
        name="initial_game_history",
        statements=_V1_STATEMENTS,
    ),
)
SCHEMA_VERSION: int = MIGRATIONS[-1].version


def apply_migrations(
    connection: sqlite3.Connection,
    migrations: Sequence[Migration] = MIGRATIONS,
) -> int:
    """把连接上的数据库升级到给定迁移序列的最新版本并返回版本号。

    默认迁移序列即应用 schema。``migrations`` 可注入仅用于验证迁移框架的测试。
    每个版本一个事务；DDL、索引和版本号一起提交/回滚。
    """
    plan: tuple[Migration, ...] = _validate_plan(migrations)
    target_version: int = plan[-1].version
    current_version: int = _read_user_version(connection)
    if current_version > target_version:
        raise SchemaVersionError(
            f"数据库 schema 版本 {current_version} 高于当前程序支持的 {target_version}"
        )
    if current_version == 0 and _has_user_schema_objects(connection):
        raise SchemaVersionError(
            "数据库非空（含表/视图/触发器等对象）但没有 schema 版本标记，"
            "拒绝擅自写入或覆盖"
        )
    if connection.in_transaction:
        raise SchemaVersionError("迁移必须在独立事务中执行，当前连接已有未提交事务")

    current: int = current_version
    for migration in plan:
        if migration.version <= current:
            continue
        if migration.version != current + 1:
            raise SchemaVersionError(
                f"迁移版本不连续：当前 {current}，下一迁移 {migration.version}"
            )
        try:
            connection.execute("BEGIN IMMEDIATE")
            for statement in migration.statements:
                connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {migration.version}")
            connection.execute("COMMIT")
        except Exception as exc:
            _rollback_quietly(connection)
            raise SchemaVersionError(
                f"迁移到 schema v{migration.version}（{migration.name}）失败："
                f"{type(exc).__name__}: {exc}"
            ) from exc
        current = migration.version
    return current


def _validate_plan(migrations: Sequence[Migration]) -> tuple[Migration, ...]:
    if not migrations:
        raise SchemaVersionError("迁移计划不能为空")
    plan: tuple[Migration, ...] = tuple(migrations)
    for index, migration in enumerate(plan, start=1):
        if not isinstance(migration, Migration):
            raise SchemaVersionError("迁移计划元素必须是 Migration")
        if migration.version != index:
            raise SchemaVersionError(
                f"迁移计划必须从 v1 连续编号：第 {index} 项是 v{migration.version}"
            )
        if not migration.name:
            raise SchemaVersionError("迁移名称不能为空")
        if not migration.statements:
            raise SchemaVersionError(f"迁移 v{migration.version} 没有语句")
    return plan


def _read_user_version(connection: sqlite3.Connection) -> int:
    row: sqlite3.Row | None = connection.execute("PRAGMA user_version").fetchone()
    if row is None:
        raise SchemaVersionError("无法读取 PRAGMA user_version")
    value: int = row[0]
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise SchemaVersionError(f"非法 user_version：{value!r}")
    return value


def _has_user_schema_objects(connection: sqlite3.Connection) -> bool:
    row: sqlite3.Row | None = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 1"
    ).fetchone()
    return row is not None


def _rollback_quietly(connection: sqlite3.Connection) -> None:
    if connection.in_transaction:
        try:
            connection.execute("ROLLBACK")
        except sqlite3.Error:
            pass
