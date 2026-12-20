"""P5 存储核心：schema/迁移、整局往返、幂等、回滚、保留上限与生命周期。"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from nte_auction.domain.decisions import (
    InstrumentDecision,
    ReportCheckRecord,
    ReportSkipReason,
)
from nte_auction.domain.enums import (
    BoxType,
    GameEndKind,
    GameResult,
    InstrumentBranch,
    InstrumentPolicyMode,
    InstrumentSkipReason,
    Venue,
)
from nte_auction.domain.observations import SettlementObservation
from nte_auction.domain.records import GameRecord
from nte_auction.models.bidding import AssistantRole
from nte_auction.models.contracts import FieldBuff
from nte_auction.storage import (
    DEFAULT_DATABASE_RELATIVE_PATH,
    MAX_SQLITE_INT,
    MAX_RETAINED_GAMES,
    MIN_SQLITE_INT,
    SCHEMA_VERSION,
    HistoryOutcome,
    SchemaVersionError,
    SqliteGameStore,
    StorageClosedError,
    default_database_path,
)
from nte_auction.storage.migrations import Migration, apply_migrations

from tests.storage_test_helpers import (
    CHILD_TABLES,
    DEFAULT_FINISHED_AT,
    DEFAULT_STARTED_AT,
    expected_canonical,
    expected_truth_grid_sorted,
    make_exited_record,
    make_rich_config,
    make_round_one_exit_record,
    make_settled_record,
    make_six_round_record,
    shift_time,
    with_box_buff,
    with_config,
    with_settlement,
)

_CHILD_TABLES: tuple[str, ...] = CHILD_TABLES


class _StoreCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path: Path = Path(self._tmp.name)
        self.db_path: Path = self.tmp_path / "history" / "auction.sqlite3"

    def open_store(
        self,
        *,
        path: Path | None = None,
        limit: int = MAX_RETAINED_GAMES,
    ) -> SqliteGameStore:
        store: SqliteGameStore = SqliteGameStore(
            path if path is not None else self.db_path,
            retention_limit=limit,
        )
        self.addCleanup(store.close)
        return store

    def raw(self, path: Path | None = None) -> sqlite3.Connection:
        connection: sqlite3.Connection = sqlite3.connect(
            str(path if path is not None else self.db_path)
        )
        connection.row_factory = sqlite3.Row
        self.addCleanup(connection.close)
        return connection

    def count_for(self, connection: sqlite3.Connection, table: str, game_id: str) -> int:
        row: sqlite3.Row = connection.execute(
            f"SELECT COUNT(*) AS n FROM {table} WHERE game_id = ?", (game_id,)
        ).fetchone()
        return int(row["n"])


def _record_at(index: int, *, game_id: str | None = None) -> GameRecord:
    return make_settled_record(
        game_id=game_id if game_id is not None else f"game-time-{index:02d}",
        run_id="run-retention",
        game_index=index + 1,
        started_at=shift_time(DEFAULT_STARTED_AT, minutes=index),
        finished_at=shift_time(DEFAULT_FINISHED_AT, minutes=index),
    )


class SchemaAndLifecycleTests(_StoreCase):
    def test_fresh_database_migrates_and_reopens(self) -> None:
        store: SqliteGameStore = self.open_store()
        self.assertEqual(store.schema_version, SCHEMA_VERSION)
        self.assertEqual(SCHEMA_VERSION, 1)
        self.assertFalse(store.is_closed)
        self.assertEqual(store.database_path, self.db_path)
        self.assertEqual(store.retention_limit, MAX_RETAINED_GAMES)
        self.assertTrue(self.db_path.exists())

        raw: sqlite3.Connection = self.raw()
        version_row: sqlite3.Row = raw.execute("PRAGMA user_version").fetchone()
        self.assertEqual(int(version_row[0]), SCHEMA_VERSION)
        tables: set[str] = {
            str(row["name"])
            for row in raw.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        self.assertIn("games", tables)
        self.assertIn("game_config", tables)
        self.assertIn("game_rounds", tables)
        self.assertIn("round_grid_items", tables)
        self.assertIn("round_infos", tables)
        self.assertIn("game_items", tables)
        journal_row: sqlite3.Row = raw.execute("PRAGMA journal_mode").fetchone()
        self.assertEqual(str(journal_row[0]).lower(), "wal")

        record: GameRecord = make_settled_record()
        self.assertTrue(store.save_game(record).ok)
        store.close()
        self.assertTrue(store.is_closed)

        reopened: SqliteGameStore = self.open_store()
        self.assertEqual(reopened.schema_version, SCHEMA_VERSION)
        self.assertEqual(reopened.count_games(), 1)
        self.assertEqual(reopened.get_game(record.game_id), expected_canonical(record))

    def test_in_memory_database_works(self) -> None:
        store: SqliteGameStore = SqliteGameStore(Path(":memory:"))
        self.addCleanup(store.close)
        record: GameRecord = make_settled_record()
        self.assertTrue(store.save_game(record).ok)
        self.assertEqual(store.count_games(), 1)
        self.assertEqual(store.get_game(record.game_id), expected_canonical(record))

    def test_newer_schema_version_is_rejected_without_data_change(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        raw: sqlite3.Connection = sqlite3.connect(str(self.db_path))
        raw.execute("CREATE TABLE marker (value TEXT NOT NULL)")
        raw.execute("INSERT INTO marker(value) VALUES ('keep')")
        raw.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
        raw.commit()
        raw.close()

        with self.assertRaises(SchemaVersionError):
            SqliteGameStore(self.db_path)

        check: sqlite3.Connection = sqlite3.connect(str(self.db_path))
        version: int = int(check.execute("PRAGMA user_version").fetchone()[0])
        names: list[str] = [
            str(row[0])
            for row in check.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        ]
        self.assertEqual(version, SCHEMA_VERSION + 1)
        self.assertIn("marker", names)
        self.assertNotIn("games", names)
        self.assertEqual(
            check.execute("SELECT value FROM marker").fetchone()[0], "keep"
        )
        check.close()

    def test_nonempty_unversioned_database_is_rejected(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        raw: sqlite3.Connection = sqlite3.connect(str(self.db_path))
        raw.execute("CREATE TABLE legacy_data (value TEXT NOT NULL)")
        raw.execute("INSERT INTO legacy_data(value) VALUES ('existing')")
        raw.commit()
        raw.close()

        with self.assertRaises(SchemaVersionError):
            SqliteGameStore(self.db_path)

        check: sqlite3.Connection = sqlite3.connect(str(self.db_path))
        version: int = int(check.execute("PRAGMA user_version").fetchone()[0])
        names: set[str] = {
            str(row[0])
            for row in check.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        self.assertEqual(version, 0)
        self.assertEqual(names, {"legacy_data"})
        self.assertEqual(
            check.execute("SELECT value FROM legacy_data").fetchone()[0], "existing"
        )
        check.close()

    def test_unversioned_view_only_database_is_rejected(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        raw: sqlite3.Connection = sqlite3.connect(str(self.db_path))
        raw.execute("CREATE VIEW legacy_view AS SELECT 1 AS value")
        raw.commit()
        raw.close()
        with self.assertRaises(SchemaVersionError):
            SqliteGameStore(self.db_path)
        check: sqlite3.Connection = sqlite3.connect(str(self.db_path))
        version: int = int(check.execute("PRAGMA user_version").fetchone()[0])
        names: set[str] = {
            str(row[0])
            for row in check.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view')"
            ).fetchall()
        }
        self.assertEqual(version, 0)
        self.assertEqual(names, {"legacy_view"})
        check.close()

    def test_migration_failure_rolls_back_all_ddl_and_version(self) -> None:
        connection: sqlite3.Connection = sqlite3.connect(
            ":memory:", isolation_level=None
        )
        self.addCleanup(connection.close)
        migrations: tuple[Migration, ...] = (
            Migration(1, "first", ("CREATE TABLE first_table (x INTEGER)",)),
            Migration(
                2,
                "broken",
                (
                    "CREATE TABLE second_table (x INTEGER)",
                    "CREATE TABLE first_table (x INTEGER)",
                ),
            ),
        )
        with self.assertRaises(SchemaVersionError):
            apply_migrations(connection, migrations)
        version: int = int(connection.execute("PRAGMA user_version").fetchone()[0])
        names: set[str] = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        self.assertEqual(version, 1)
        self.assertEqual(names, {"first_table"})
        self.assertFalse(connection.in_transaction)

    def test_first_migration_failure_leaves_empty_unversioned_database(self) -> None:
        connection: sqlite3.Connection = sqlite3.connect(
            ":memory:", isolation_level=None
        )
        self.addCleanup(connection.close)
        migration: Migration = Migration(
            1,
            "broken-first",
            ("CREATE TABLE partial (x INTEGER)", "THIS IS NOT SQL"),
        )
        with self.assertRaises(SchemaVersionError):
            apply_migrations(connection, (migration,))
        version: int = int(connection.execute("PRAGMA user_version").fetchone()[0])
        names: list[str] = [
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        ]
        self.assertEqual(version, 0)
        self.assertEqual(names, [])
        self.assertFalse(connection.in_transaction)

    def test_migration_plan_must_be_contiguous_from_one(self) -> None:
        connection: sqlite3.Connection = sqlite3.connect(
            ":memory:", isolation_level=None
        )
        self.addCleanup(connection.close)
        with self.assertRaises(SchemaVersionError):
            apply_migrations(
                connection,
                (Migration(2, "skip-one", ("CREATE TABLE x (a INTEGER)",)),),
            )

    def test_closed_store_rejects_save_and_queries(self) -> None:
        store: SqliteGameStore = self.open_store()
        store.close()
        store.close()
        self.assertTrue(store.is_closed)
        failed = store.save_game(make_settled_record())
        self.assertFalse(failed.ok)
        self.assertIsNotNone(failed.error)
        with self.assertRaises(StorageClosedError):
            store.list_games()
        with self.assertRaises(StorageClosedError):
            store.count_games()
        with self.assertRaises(StorageClosedError):
            store.get_game("game-settled-0001")

    def test_context_manager_closes_connection(self) -> None:
        with SqliteGameStore(self.db_path) as store:
            self.assertTrue(store.save_game(make_settled_record()).ok)
            self.assertFalse(store.is_closed)
        self.assertTrue(store.is_closed)

    def test_retention_limit_validation_and_hard_cap(self) -> None:
        self.assertEqual(MAX_RETAINED_GAMES, 10000)
        invalid_values: tuple[int, ...] = (0, -1, MAX_RETAINED_GAMES + 1)
        for value in invalid_values:
            with self.assertRaises(ValueError):
                SqliteGameStore(self.db_path, retention_limit=value)
            self.assertFalse(self.db_path.exists())
        with self.assertRaises(ValueError):
            SqliteGameStore(self.db_path, retention_limit=True)
        with self.assertRaises(ValueError):
            SqliteGameStore(self.db_path, retention_limit=2.5)
        with self.assertRaises(TypeError):
            SqliteGameStore(str(self.db_path))
        minimum: SqliteGameStore = self.open_store(limit=1)
        self.assertEqual(minimum.retention_limit, 1)

    def test_default_database_path_is_under_run_directory_data(self) -> None:
        self.assertEqual(
            DEFAULT_DATABASE_RELATIVE_PATH,
            Path("data") / "auction.sqlite3",
        )
        self.assertEqual(
            default_database_path(),
            Path.cwd() / "data" / "auction.sqlite3",
        )

    def test_reopen_with_smaller_limit_trims_oldest_and_cascades(self) -> None:
        first: SqliteGameStore = self.open_store()
        for index in range(5):
            self.assertTrue(first.save_game(_record_at(index)).ok)
        first.close()

        second: SqliteGameStore = self.open_store(limit=3)
        self.assertEqual(second.count_games(), 3)
        self.assertEqual(
            [item.game_id for item in second.list_games().items],
            ["game-time-04", "game-time-03", "game-time-02"],
        )
        raw: sqlite3.Connection = self.raw()
        for evicted in ("game-time-00", "game-time-01"):
            for table in _CHILD_TABLES:
                self.assertEqual(self.count_for(raw, table, evicted), 0, table)
        for kept in ("game-time-02", "game-time-03", "game-time-04"):
            self.assertGreater(self.count_for(raw, "round_grid_items", kept), 0)
            self.assertGreater(self.count_for(raw, "game_items", kept), 0)
        self.assertEqual(raw.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_schema_on_delete_cascade_removes_every_child(self) -> None:
        store: SqliteGameStore = self.open_store()
        first: GameRecord = _record_at(0)
        second: GameRecord = _record_at(1)
        self.assertTrue(store.save_game(first).ok)
        self.assertTrue(store.save_game(second).ok)
        raw: sqlite3.Connection = self.raw()
        raw.execute("PRAGMA foreign_keys = ON")
        raw.execute("DELETE FROM games WHERE game_id = ?", (first.game_id,))
        raw.commit()
        for table in _CHILD_TABLES:
            self.assertEqual(self.count_for(raw, table, first.game_id), 0, table)
            self.assertGreater(self.count_for(raw, table, second.game_id), 0, table)
        self.assertEqual(raw.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(store.count_games(), 1)
        self.assertIsNone(store.get_game(first.game_id))
        self.assertEqual(store.get_game(second.game_id), expected_canonical(second))


class RoundTripTests(_StoreCase):
    def test_rich_settled_roundtrip_canonicalizes_only_truth_grid(self) -> None:
        store: SqliteGameStore = self.open_store()
        record: GameRecord = make_settled_record()
        self.assertTrue(store.save_game(record).ok)
        loaded: GameRecord | None = store.get_game(record.game_id)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded, expected_canonical(record))
        self.assertNotEqual(loaded, record)
        self.assertEqual(
            [item.item_id for item in loaded.final_grid],
            [31, 21, 11],
        )
        self.assertEqual(loaded.final_grid, expected_truth_grid_sorted())
        # 每回合累计快照 grid 保留原始观测顺序（不是最终真值网格）。
        for round_no in (1, 2):
            self.assertEqual(
                loaded.rounds[round_no - 1].final_snapshot.grid,
                record.rounds[round_no - 1].final_snapshot.grid,
            )
        self.assertEqual(loaded.rounds[0].final_snapshot.players[1].name, "我")
        self.assertTrue(loaded.rounds[0].final_snapshot.players[1].is_myself)
        self.assertEqual(
            loaded.rounds[0].final_snapshot.infos,
            record.rounds[0].final_snapshot.infos,
        )
        summary = store.list_games().items[0]
        self.assertEqual(summary.game_id, record.game_id)
        self.assertEqual(summary.outcome, HistoryOutcome.OTHER_WON)
        self.assertTrue(summary.is_complete)
        self.assertEqual(summary.round_count, 2)
        self.assertEqual(summary.box, BoxType.CORAL_MECHANICAL)
        self.assertEqual(summary.buff, FieldBuff.GOLD_DOUBLE)
        self.assertIsNotNone(summary.settlement)
        assert summary.settlement is not None
        self.assertEqual(summary.settlement.winner_name, "我")
        self.assertEqual(summary.settlement.deal_price, 1_000_000)
        self.assertEqual(summary.settlement.actual_value, 1_080_000)
        self.assertEqual(summary.settlement.profit_loss, 80_000)
        self.assertEqual(summary.settlement.bonus, 12_345)
        self.assertEqual(summary.started_at, DEFAULT_STARTED_AT)
        self.assertEqual(summary.finished_at, DEFAULT_FINISHED_AT)

    def test_six_round_game_roundtrips_all_rounds_in_order(self) -> None:
        store: SqliteGameStore = self.open_store()
        record: GameRecord = make_six_round_record()
        self.assertTrue(store.save_game(record).ok)
        loaded: GameRecord | None = store.get_game(record.game_id)
        self.assertEqual(loaded, expected_canonical(record))
        assert loaded is not None
        self.assertEqual(len(loaded.rounds), 6)
        self.assertEqual([r.round_no for r in loaded.rounds], [1, 2, 3, 4, 5, 6])
        self.assertEqual(store.list_games().items[0].round_count, 6)
        self.assertIsNone(loaded.rounds[2].valuation)
        self.assertIsNone(loaded.rounds[2].report_check)
        self.assertIsNone(loaded.rounds[2].condition_evaluation)
        self.assertIsNone(loaded.rounds[2].instrument_action)
        self.assertEqual(
            loaded.rounds[2].instrument_skip_reason,
            InstrumentSkipReason.POLICY_DISABLED,
        )

    def test_optional_round_structures_can_all_be_absent(self) -> None:
        base: GameRecord = make_settled_record(game_id="game-null-optionals")
        first, second = base.rounds
        second = replace(
            second,
            instrument_decision=InstrumentDecision(
                round_no=2,
                mode=InstrumentPolicyMode.NONE,
                branch=InstrumentBranch.NONE,
                chosen=None,
                skip_reason=InstrumentSkipReason.POLICY_DISABLED,
            ),
            condition_evaluation=None,
            instrument_skip_reason=InstrumentSkipReason.POLICY_DISABLED,
            instrument_action=None,
            valuation=None,
            report_check=None,
            exit_decision=None,
        )
        record: GameRecord = replace(base, rounds=(first, second))
        store: SqliteGameStore = self.open_store()
        self.assertTrue(store.save_game(record).ok)
        self.assertEqual(store.get_game(record.game_id), expected_canonical(record))

    def test_chosen_instrument_but_insufficient_time_and_disabled_report(self) -> None:
        base: GameRecord = make_settled_record(game_id="game-skip-after-choice")
        first, second = base.rounds
        second = replace(
            second,
            final_snapshot=replace(
                second.final_snapshot, used_instrument_this_round=None
            ),
            instrument_skip_reason=InstrumentSkipReason.INSUFFICIENT_TIME,
            instrument_action=None,
            report_check=ReportCheckRecord(
                performed=False, skip_reason=ReportSkipReason.DISABLED
            ),
        )
        record: GameRecord = replace(base, rounds=(first, second))
        store: SqliteGameStore = self.open_store()
        self.assertTrue(store.save_game(record).ok)
        loaded: GameRecord | None = store.get_game(record.game_id)
        self.assertEqual(loaded, expected_canonical(record))
        assert loaded is not None
        last = loaded.rounds[1]
        self.assertIsNotNone(last.instrument_decision.chosen)
        self.assertIsNone(last.instrument_decision.skip_reason)
        self.assertEqual(
            last.instrument_skip_reason, InstrumentSkipReason.INSUFFICIENT_TIME
        )
        self.assertIsNone(last.instrument_action)
        self.assertIsNone(last.final_snapshot.used_instrument_this_round)
        assert last.report_check is not None
        self.assertFalse(last.report_check.performed)
        self.assertEqual(last.report_check.skip_reason, ReportSkipReason.DISABLED)

    def test_nullable_box_and_buff_roundtrip_without_inventing_standard(self) -> None:
        record: GameRecord = with_box_buff(
            make_settled_record(game_id="game-unknown-box-buff"),
            box=None,
            buff=None,
        )
        store: SqliteGameStore = self.open_store()
        self.assertTrue(store.save_game(record).ok)
        loaded: GameRecord | None = store.get_game(record.game_id)
        self.assertEqual(loaded, expected_canonical(record))
        assert loaded is not None
        for round_record in loaded.rounds:
            self.assertIsNone(round_record.final_snapshot.box)
            self.assertIsNone(round_record.final_snapshot.buff)
        summary = store.list_games().items[0]
        self.assertIsNone(summary.box)
        self.assertIsNone(summary.buff)
        raw: sqlite3.Connection = self.raw()
        row: sqlite3.Row = raw.execute(
            "SELECT box, buff FROM games WHERE game_id = ?", (record.game_id,)
        ).fetchone()
        self.assertIsNone(row["box"])
        self.assertIsNone(row["buff"])

    def test_exited_roundtrip_has_no_truth_or_settlement(self) -> None:
        store: SqliteGameStore = self.open_store()
        record: GameRecord = make_exited_record()
        self.assertTrue(store.save_game(record).ok)
        loaded: GameRecord | None = store.get_game(record.game_id)
        self.assertEqual(loaded, record)
        assert loaded is not None
        self.assertIsNone(loaded.settlement)
        self.assertIsNone(loaded.result)
        self.assertEqual(loaded.final_grid, ())
        self.assertEqual(loaded.end_kind, GameEndKind.EXITED)
        last = loaded.rounds[-1]
        self.assertIsNone(last.final_bid_plan)
        self.assertIsNone(last.valuation)
        self.assertIsNone(last.report_check)
        self.assertIsNone(last.instrument_action)
        self.assertEqual(len(last.exit_actions), 2)
        self.assertEqual(last.bid_actions, ())
        summary = store.list_games().items[0]
        self.assertEqual(summary.outcome, HistoryOutcome.EXITED)
        self.assertFalse(summary.is_complete)
        self.assertIsNone(summary.settlement)
        self.assertEqual(summary.round_count, 2)
        raw: sqlite3.Connection = self.raw()
        self.assertEqual(self.count_for(raw, "game_items", record.game_id), 0)
        game_row: sqlite3.Row = raw.execute(
            "SELECT end_kind, result, winner_name, deal_price, actual_value, "
            "profit_loss, bonus FROM games WHERE game_id = ?",
            (record.game_id,),
        ).fetchone()
        self.assertEqual(game_row["end_kind"], "exited")
        for column in (
            "result",
            "winner_name",
            "deal_price",
            "actual_value",
            "profit_loss",
            "bonus",
        ):
            self.assertIsNone(game_row[column], column)

    def test_exit_in_round_one_roundtrips_without_bid_or_truth(self) -> None:
        store: SqliteGameStore = self.open_store()
        record: GameRecord = make_round_one_exit_record()
        self.assertTrue(store.save_game(record).ok)
        loaded: GameRecord | None = store.get_game(record.game_id)
        self.assertEqual(loaded, record)
        assert loaded is not None
        self.assertEqual(len(loaded.rounds), 1)
        self.assertEqual(loaded.rounds[0].outcome.value, "exited")
        self.assertIsNone(loaded.rounds[0].bidding)
        self.assertIsNone(loaded.rounds[0].valuation)
        self.assertIsNone(loaded.rounds[0].report_check)
        self.assertIsNone(loaded.rounds[0].final_bid_plan)
        self.assertEqual(loaded.rounds[0].bid_actions, ())
        self.assertEqual(len(loaded.rounds[0].exit_actions), 2)
        summary = store.list_games().items[0]
        self.assertEqual(summary.outcome, HistoryOutcome.EXITED)
        self.assertEqual(summary.round_count, 1)
        raw: sqlite3.Connection = self.raw()
        self.assertEqual(self.count_for(raw, "game_items", record.game_id), 0)

    def test_no_sale_and_self_won_roundtrip(self) -> None:
        store: SqliteGameStore = self.open_store()
        no_sale: GameRecord = make_settled_record(
            game_id="game-no-sale",
            game_index=1,
            result=GameResult.NO_SALE,
            winner_name="",
            deal_price=0,
            actual_value=900_000,
            profit_loss=0,
            bonus=5_000,
        )
        self_won: GameRecord = make_settled_record(
            game_id="game-self-won",
            game_index=2,
            result=GameResult.SELF_WON,
            winner_name="我",
            deal_price=3_000_000,
            actual_value=2_800_000,
            profit_loss=-200_000,
            bonus=0,
        )
        self.assertTrue(store.save_game(no_sale).ok)
        self.assertTrue(store.save_game(self_won).ok)
        self.assertEqual(
            store.get_game(no_sale.game_id), expected_canonical(no_sale)
        )
        self.assertEqual(
            store.get_game(self_won.game_id), expected_canonical(self_won)
        )
        by_id = {item.game_id: item for item in store.list_games().items}
        self.assertEqual(by_id["game-no-sale"].outcome, HistoryOutcome.NO_SALE)
        self.assertEqual(by_id["game-self-won"].outcome, HistoryOutcome.SELF_WON)
        assert by_id["game-no-sale"].settlement is not None
        self.assertEqual(by_id["game-no-sale"].settlement.winner_name, "")
        self.assertEqual(by_id["game-no-sale"].settlement.deal_price, 0)
        self.assertIsNotNone(by_id["game-self-won"].settlement)

    def test_integer_boundaries_roundtrip_and_overflow_is_rejected(self) -> None:
        store: SqliteGameStore = self.open_store()
        base: GameRecord = make_settled_record(game_id="game-int-max")
        settlement = base.settlement
        assert settlement is not None
        max_record: GameRecord = with_settlement(
            base, replace(settlement, profit_loss=MAX_SQLITE_INT)
        )
        self.assertTrue(store.save_game(max_record).ok)
        loaded_max: GameRecord | None = store.get_game(max_record.game_id)
        self.assertEqual(loaded_max, expected_canonical(max_record))
        assert loaded_max is not None
        assert loaded_max.settlement is not None
        self.assertEqual(loaded_max.settlement.profit_loss, MAX_SQLITE_INT)
        summaries = {item.game_id: item for item in store.list_games().items}
        assert summaries[max_record.game_id].settlement is not None
        self.assertEqual(
            summaries[max_record.game_id].settlement.profit_loss, MAX_SQLITE_INT
        )

        min_record: GameRecord = with_settlement(
            replace(base, game_id="game-int-min", game_index=2),
            replace(settlement, profit_loss=MIN_SQLITE_INT),
        )
        self.assertTrue(store.save_game(min_record).ok)
        loaded_min: GameRecord | None = store.get_game(min_record.game_id)
        self.assertEqual(loaded_min, expected_canonical(min_record))
        assert loaded_min is not None
        assert loaded_min.settlement is not None
        self.assertEqual(loaded_min.settlement.profit_loss, MIN_SQLITE_INT)

        overflow_records: tuple[GameRecord, ...] = (
            with_settlement(
                replace(base, game_id="game-overflow-profit"),
                replace(settlement, profit_loss=MAX_SQLITE_INT + 1),
            ),
            with_settlement(
                replace(base, game_id="game-overflow-deal"),
                replace(
                    settlement,
                    deal_price=MAX_SQLITE_INT + 1,
                    actual_value=MAX_SQLITE_INT + 2,
                    profit_loss=0,
                ),
            ),
            replace(
                base,
                game_id="game-overflow-index",
                game_index=MAX_SQLITE_INT + 1,
            ),
            with_settlement(
                replace(base, game_id="game-underflow-profit"),
                replace(settlement, profit_loss=MIN_SQLITE_INT - 1),
            ),
        )
        for record in overflow_records:
            with self.subTest(game_id=record.game_id):
                result = store.save_game(record)
                self.assertFalse(result.ok)
                self.assertIsNotNone(result.error)
                assert result.error is not None
                self.assertIn("64", result.error)
                self.assertIsNone(store.get_game(record.game_id))
        self.assertEqual(store.count_games(), 2)
        raw: sqlite3.Connection = self.raw()
        for record in overflow_records:
            for table in _CHILD_TABLES:
                self.assertEqual(self.count_for(raw, table, record.game_id), 0, table)

    def test_enums_are_stored_as_stable_strings_not_names_or_ordinals(self) -> None:
        store: SqliteGameStore = self.open_store()
        record: GameRecord = make_settled_record()
        self.assertTrue(store.save_game(record).ok)
        raw: sqlite3.Connection = self.raw()
        game: sqlite3.Row = raw.execute(
            "SELECT * FROM games WHERE game_id = ?", (record.game_id,)
        ).fetchone()
        self.assertEqual(game["end_kind"], "settled")
        self.assertEqual(game["result"], "other_won")
        self.assertEqual(game["box"], BoxType.CORAL_MECHANICAL.value)
        self.assertEqual(game["buff"], FieldBuff.GOLD_DOUBLE.value)
        self.assertNotEqual(game["box"], "CORAL_MECHANICAL")
        config: sqlite3.Row = raw.execute(
            "SELECT * FROM game_config WHERE game_id = ?", (record.game_id,)
        ).fetchone()
        self.assertEqual(config["venue"], Venue.CORAL.value)
        self.assertEqual(config["assistant"], AssistantRole.HANIYA.value)
        self.assertEqual(config["exit_strategy"], "threshold_per_round")
        self.assertEqual(config["report_check_enabled"], 1)
        self.assertEqual(config["budget_ratio"], (0.125).hex())
        self.assertEqual(config["round_time_budget_seconds"], (37.5).hex())
        round1: sqlite3.Row = raw.execute(
            "SELECT * FROM game_rounds WHERE game_id = ? AND round_no = 1",
            (record.game_id,),
        ).fetchone()
        self.assertEqual(round1["outcome"], "bid_confirmed")
        self.assertEqual(round1["decision_branch"], "fallback")
        self.assertEqual(round1["valuation_reliability"], "ok")
        self.assertEqual(round1["bidding_intent"], "win")
        self.assertEqual(round1["exit_reason"], "threshold_not_met")
        self.assertEqual(round1["report_performed"], 1)
        self.assertEqual(round1["bid_plan_clamped_by_assets"], 1)
        self.assertEqual(round1["used_instrument_this_round"], "二格均价仪器")

        action_rows: list[sqlite3.Row] = raw.execute(
            "SELECT * FROM round_actions WHERE game_id = ? AND round_no = 1 "
            "AND category = 'bid' ORDER BY seq",
            (record.game_id,),
        ).fetchall()
        self.assertEqual(
            [row["dispatch_status"] for row in action_rows],
            ["not_sent", "sent", "uncertain", "sent", "sent", "sent"],
        )
        self.assertEqual(action_rows[0]["action_kind"], "clear_bid_amount")
        self.assertEqual(action_rows[0]["ledger_status"], "failed")
        self.assertEqual(action_rows[2]["ledger_status"], "uncertain")
        self.assertIsNone(action_rows[3]["ledger_status"])
        self.assertEqual(action_rows[2]["error"], "金额回读不一致")

        condition_rows: list[sqlite3.Row] = raw.execute(
            "SELECT * FROM config_conditions WHERE game_id = ? AND round_no = 1 "
            "ORDER BY rule_index",
            (record.game_id,),
        ).fetchall()
        self.assertEqual(
            [row["kind"] for row in condition_rows],
            ["shape_exists", "quality_exists", "box_is"],
        )
        info_kinds: list[str] = [
            str(row["kind"])
            for row in raw.execute(
                "SELECT kind FROM round_infos WHERE game_id = ? AND round_no = 1 "
                "ORDER BY seq",
                (record.game_id,),
            ).fetchall()
        ]
        self.assertEqual(
            info_kinds,
            [
                "cells_avg",
                "total_count",
                "tier_set_count",
                "tier_count",
                "total_cells",
                "tier_cells",
                "tier_sum",
                "tier_avg",
            ],
        )
        quality_values: list[str] = [
            str(row["quality"])
            for row in raw.execute(
                "SELECT quality FROM config_condition_qualities "
                "WHERE game_id = ? AND round_no = 1 ORDER BY seq",
                (record.game_id,),
            ).fetchall()
        ]
        self.assertEqual(
            quality_values,
            ["金色", "红色", "紫色"],
        )

    def test_duplicate_identical_save_is_idempotent(self) -> None:
        store: SqliteGameStore = self.open_store()
        record: GameRecord = make_settled_record()
        self.assertTrue(store.save_game(record).ok)
        raw: sqlite3.Connection = self.raw()
        before: dict[str, int] = {
            table: int(raw.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in ("games", *_CHILD_TABLES)
        }

        # 新对象、同样的未排序真值网格：规范化后应判定为同一条记录。
        fresh: GameRecord = make_settled_record()
        self.assertTrue(store.save_game(fresh).ok)
        self.assertEqual(store.count_games(), 1)

        # 同一时刻的 +08:00 表示与 UTC 相等，也属于相同内容。
        shifted_zone: timezone = timezone(timedelta(hours=8))
        offset_record: GameRecord = replace(
            record,
            started_at=record.started_at.astimezone(shifted_zone),
            finished_at=record.finished_at.astimezone(shifted_zone),
        )
        self.assertTrue(store.save_game(offset_record).ok)
        self.assertEqual(store.count_games(), 1)
        after: dict[str, int] = {
            table: int(raw.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in ("games", *_CHILD_TABLES)
        }
        self.assertEqual(before, after)

    def test_duplicate_conflicting_save_is_rejected_without_overwrite(self) -> None:
        store: SqliteGameStore = self.open_store()
        record: GameRecord = make_settled_record()
        self.assertTrue(store.save_game(record).ok)
        conflict: GameRecord = make_settled_record(
            game_id=record.game_id,
            game_index=record.game_index,
            winner_name="阿青",
            result=GameResult.OTHER_WON,
            deal_price=2_000_000,
            actual_value=1_080_000,
            profit_loss=-920_000,
            bonus=0,
        )
        result = store.save_game(conflict)
        self.assertFalse(result.ok)
        self.assertIsNotNone(result.error)
        assert result.error is not None
        self.assertIn("已存在", result.error)
        self.assertEqual(store.count_games(), 1)
        self.assertEqual(store.get_game(record.game_id), expected_canonical(record))
        raw: sqlite3.Connection = self.raw()
        row: sqlite3.Row = raw.execute(
            "SELECT deal_price, actual_value, profit_loss, bonus FROM games "
            "WHERE game_id = ?",
            (record.game_id,),
        ).fetchone()
        self.assertEqual(row["deal_price"], 1_000_000)
        self.assertEqual(row["actual_value"], 1_080_000)
        self.assertEqual(row["profit_loss"], 80_000)
        self.assertEqual(row["bonus"], 12_345)

    def test_save_rejects_non_record_and_naive_timestamps(self) -> None:
        store: SqliteGameStore = self.open_store()
        failed = store.save_game("not a GameRecord")
        self.assertFalse(failed.ok)
        self.assertIsNotNone(failed.error)

        aware: GameRecord = make_settled_record(game_id="game-naive")
        naive: GameRecord = replace(
            aware,
            started_at=datetime(2026, 12, 20, 4, 0, 0),
            finished_at=datetime(2026, 12, 20, 4, 5, 0),
        )
        result = store.save_game(naive)
        self.assertFalse(result.ok)
        self.assertIsNotNone(result.error)
        assert result.error is not None
        self.assertIn("时区", result.error)
        self.assertEqual(store.count_games(), 0)
        raw: sqlite3.Connection = self.raw()
        for table in ("games", *_CHILD_TABLES):
            self.assertEqual(
                int(raw.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]),
                0,
                table,
            )
        self.assertTrue(store.save_game(aware).ok)
        self.assertEqual(store.get_game(aware.game_id), expected_canonical(aware))

    def test_failure_on_last_table_rolls_back_entire_game(self) -> None:
        store: SqliteGameStore = self.open_store()
        baseline: GameRecord = _record_at(0, game_id="game-baseline")
        self.assertTrue(store.save_game(baseline).ok)
        raw: sqlite3.Connection = self.raw()
        before: dict[str, int] = {
            table: int(raw.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in ("games", *_CHILD_TABLES)
        }

        target_id: str = "game-trigger-failure"
        raw.execute(
            "CREATE TRIGGER fail_game_items BEFORE INSERT ON game_items "
            f"WHEN NEW.game_id = '{target_id}' "
            "BEGIN SELECT RAISE(ABORT, 'forced game_items failure'); END"
        )
        raw.commit()

        failing: GameRecord = _record_at(1, game_id=target_id)
        result = store.save_game(failing)
        self.assertFalse(result.ok)
        self.assertIsNotNone(result.error)
        assert result.error is not None
        self.assertIn("forced game_items failure", result.error)
        self.assertEqual(store.count_games(), 1)
        self.assertIsNone(store.get_game(target_id))
        self.assertEqual(store.get_game(baseline.game_id), expected_canonical(baseline))

        new_counts: dict[str, int] = {
            table: int(raw.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in ("games", *_CHILD_TABLES)
        }
        self.assertEqual(before, new_counts)
        for table in _CHILD_TABLES:
            self.assertEqual(self.count_for(raw, table, target_id), 0, table)

        raw.execute("DROP TRIGGER fail_game_items")
        raw.commit()
        self.assertTrue(store.save_game(failing).ok)
        self.assertEqual(store.count_games(), 2)
        self.assertEqual(store.get_game(target_id), expected_canonical(failing))


class RetentionTests(_StoreCase):
    def test_retention_keeps_newest_finished_games_not_last_inserted(self) -> None:
        store: SqliteGameStore = self.open_store(limit=3)
        for index in (4, 0, 2, 1, 3):
            self.assertTrue(store.save_game(_record_at(index)).ok)
        self.assertEqual(store.count_games(), 3)
        self.assertEqual(
            [item.game_id for item in store.list_games().items],
            ["game-time-04", "game-time-03", "game-time-02"],
        )
        self.assertIsNone(store.get_game("game-time-00"))
        self.assertIsNone(store.get_game("game-time-01"))

    def test_finished_time_tie_breaks_by_newer_insertion(self) -> None:
        store: SqliteGameStore = self.open_store(limit=2)
        same_time: datetime = DEFAULT_FINISHED_AT
        records: list[GameRecord] = [
            _record_at(0, game_id="game-tie-first"),
            _record_at(0, game_id="game-tie-second"),
            _record_at(0, game_id="game-tie-third"),
        ]
        for record in records:
            self.assertTrue(store.save_game(record).ok)
        self.assertEqual(
            [item.game_id for item in store.list_games().items],
            ["game-tie-third", "game-tie-second"],
        )

    def test_retention_eviction_cascades_every_child_table(self) -> None:
        store: SqliteGameStore = self.open_store(limit=2)
        records: tuple[GameRecord, ...] = (
            _record_at(0, game_id="game-evict-0"),
            _record_at(1, game_id="game-evict-1"),
            _record_at(2, game_id="game-evict-2"),
        )
        for record in records:
            self.assertTrue(store.save_game(record).ok)
        raw: sqlite3.Connection = self.raw()
        evicted_id: str = records[0].game_id
        for table in _CHILD_TABLES:
            self.assertEqual(self.count_for(raw, table, evicted_id), 0, table)
        for record in records[1:]:
            for table in _CHILD_TABLES:
                self.assertGreater(
                    self.count_for(raw, table, record.game_id), 0, f"{table} {record.game_id}"
                )
        self.assertEqual(raw.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(store.count_games(), 2)

    def test_saving_game_older_than_window_is_evicted_immediately(self) -> None:
        store: SqliteGameStore = self.open_store(limit=2)
        self.assertTrue(store.save_game(_record_at(2, game_id="game-new-2")).ok)
        self.assertTrue(store.save_game(_record_at(1, game_id="game-new-1")).ok)
        # 该局完成时间早于当前所有保留局：按完成时间窗口规则插入后即被淘汰。
        result = store.save_game(_record_at(0, game_id="game-too-old"))
        self.assertTrue(result.ok)
        self.assertEqual(store.count_games(), 2)
        self.assertIsNone(store.get_game("game-too-old"))
        self.assertEqual(
            [item.game_id for item in store.list_games().items],
            ["game-new-2", "game-new-1"],
        )
        raw: sqlite3.Connection = self.raw()
        for table in _CHILD_TABLES:
            self.assertEqual(self.count_for(raw, table, "game-too-old"), 0, table)

    def test_idempotent_save_does_not_change_retention(self) -> None:
        store: SqliteGameStore = self.open_store(limit=2)
        first: GameRecord = _record_at(0, game_id="game-keep-a")
        second: GameRecord = _record_at(1, game_id="game-keep-b")
        self.assertTrue(store.save_game(first).ok)
        self.assertTrue(store.save_game(second).ok)
        self.assertTrue(store.save_game(first).ok)
        self.assertEqual(store.count_games(), 2)
        self.assertEqual(
            [item.game_id for item in store.list_games().items],
            ["game-keep-b", "game-keep-a"],
        )

    def test_prune_failure_rolls_back_insert_and_keeps_old_retention_set(self) -> None:
        store: SqliteGameStore = self.open_store(limit=2)
        first: GameRecord = _record_at(0, game_id="game-prune-a")
        second: GameRecord = _record_at(1, game_id="game-prune-b")
        third: GameRecord = _record_at(2, game_id="game-prune-c")
        self.assertTrue(store.save_game(first).ok)
        self.assertTrue(store.save_game(second).ok)
        raw: sqlite3.Connection = self.raw()
        raw.execute(
            "CREATE TRIGGER fail_retention_prune BEFORE DELETE ON games "
            "WHEN OLD.game_id = 'game-prune-a' "
            "BEGIN SELECT RAISE(ABORT, 'forced retention prune failure'); END"
        )
        raw.commit()

        result = store.save_game(third)
        self.assertFalse(result.ok)
        self.assertIsNotNone(result.error)
        assert result.error is not None
        self.assertIn("forced retention prune failure", result.error)
        self.assertEqual(store.count_games(), 2)
        self.assertIsNone(store.get_game(third.game_id))
        self.assertEqual(store.get_game(first.game_id), expected_canonical(first))
        self.assertEqual(store.get_game(second.game_id), expected_canonical(second))
        for table in _CHILD_TABLES:
            self.assertEqual(self.count_for(raw, table, third.game_id), 0, table)
        self.assertEqual(raw.execute("PRAGMA foreign_key_check").fetchall(), [])

        raw.execute("DROP TRIGGER fail_retention_prune")
        raw.commit()
        self.assertTrue(store.save_game(third).ok)
        self.assertEqual(store.count_games(), 2)
        self.assertIsNone(store.get_game(first.game_id))
        self.assertEqual(store.get_game(second.game_id), expected_canonical(second))
        self.assertEqual(store.get_game(third.game_id), expected_canonical(third))


if __name__ == "__main__":
    unittest.main()
