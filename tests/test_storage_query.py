"""P5 只读查询：筛选、时间/金额边界、分页、摘要、统计与坏数据失败。"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from nte_auction.domain.enums import (
    BoxType,
    GameEndKind,
    GameResult,
    Venue,
)
from nte_auction.domain.observations import SettlementObservation
from nte_auction.domain.records import GameRecord
from nte_auction.models.bidding import AssistantRole
from nte_auction.models.catalog import ItemType, Quality
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.geometry import GridPos, GridShape
from nte_auction.models.valuation.contracts import GridItem
from nte_auction.storage import (
    GameFilter,
    HistoryOutcome,
    IntRange,
    ItemOccurrence,
    MAX_SQLITE_INT,
    MIN_SQLITE_INT,
    SqliteGameStore,
    StorageDataError,
)

from tests.storage_test_helpers import (
    DEFAULT_FINISHED_AT,
    DEFAULT_STARTED_AT,
    config_variant,
    make_exited_record,
    make_rich_config,
    make_settled_record,
    shift_time,
    with_box_buff,
    with_config,
    with_settlement,
)


def _dataset() -> dict[str, GameRecord]:
    base_config = make_rich_config()

    def times(index: int) -> tuple[datetime, datetime]:
        return (
            shift_time(DEFAULT_STARTED_AT, minutes=index * 10),
            shift_time(DEFAULT_FINISHED_AT, minutes=index * 10),
        )

    a_start, a_finish = times(0)
    b_start, b_finish = times(1)
    c_start, c_finish = times(2)
    d_start, d_finish = times(3)
    e_start, e_finish = times(4)
    f_start, f_finish = times(5)

    config_b = config_variant(
        base_config,
        venue=Venue.SEA_SHELL,
        assistant=AssistantRole.ADLER,
        valuation_model_id="valuation_beta",
        valuation_config="config_beta",
        bidding_model_id="bidding_beta",
    )
    b = make_settled_record(
        game_id="game-b",
        run_id="run-query",
        game_index=2,
        started_at=b_start,
        finished_at=b_finish,
        config=config_b,
        result=GameResult.SELF_WON,
        winner_name="我",
        deal_price=3_000_000,
        actual_value=2_800_000,
        profit_loss=-200_000,
        bonus=0,
    )
    b = with_box_buff(
        with_config(b, config_b), box=BoxType.SHELL_SOAKED, buff=FieldBuff.STANDARD
    )

    config_c = config_variant(
        base_config,
        venue=Venue.PEARL,
        assistant=AssistantRole.XIAOZHI,
        valuation_model_id="valuation_gamma",
        valuation_config="config_gamma",
        bidding_model_id="bidding_gamma",
    )
    c = make_settled_record(
        game_id="game-c",
        run_id="run-query",
        game_index=3,
        started_at=c_start,
        finished_at=c_finish,
        config=config_c,
        result=GameResult.NO_SALE,
        winner_name="",
        deal_price=0,
        actual_value=900_000,
        profit_loss=0,
        bonus=5_000,
    )
    c = with_box_buff(
        with_config(c, config_c), box=BoxType.PEARL_BRIGHT, buff=FieldBuff.DARK
    )

    config_d = config_variant(
        base_config,
        valuation_config="config_delta",
        bidding_model_id="bidding_beta",
    )
    d = make_settled_record(
        game_id="game-d",
        run_id="run-query",
        game_index=4,
        started_at=d_start,
        finished_at=d_finish,
        config=config_d,
        result=GameResult.OTHER_WON,
        winner_name="老周",
        deal_price=1_500_000,
        actual_value=1_350_000,
        profit_loss=-150_000,
        bonus=0,
    )
    d = with_box_buff(d, box=BoxType.CORAL_MECHANICAL, buff=FieldBuff.PURPLE_DOUBLE)

    e = make_exited_record(
        game_id="game-e",
        run_id="run-query",
        game_index=5,
        started_at=e_start,
        finished_at=e_finish,
    )

    config_f = config_variant(
        base_config,
        venue=Venue.PEARL,
        assistant=AssistantRole.XIAOZHI,
        valuation_model_id="valuation_gamma",
        valuation_config="config_gamma",
        bidding_model_id="simple_linear",
    )
    f = make_settled_record(
        game_id="game-f",
        run_id="run-query",
        game_index=6,
        started_at=f_start,
        finished_at=f_finish,
        config=config_f,
        result=GameResult.SELF_WON,
        winner_name="我",
        deal_price=5_000_000,
        actual_value=5_200_000,
        profit_loss=200_000,
        bonus=100,
    )
    f = with_box_buff(
        with_config(f, config_f), box=BoxType.PEARL_BRIGHT, buff=FieldBuff.GOLD_DOUBLE
    )

    a = make_settled_record(
        game_id="game-a",
        run_id="run-query",
        game_index=1,
        started_at=a_start,
        finished_at=a_finish,
    )
    return {"a": a, "b": b, "c": c, "d": d, "e": e, "f": f}


def _finish(minutes: int) -> datetime:
    return shift_time(DEFAULT_FINISHED_AT, minutes=minutes)


def _start(minutes: int) -> datetime:
    return shift_time(DEFAULT_STARTED_AT, minutes=minutes)


class _QueryCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path: Path = Path(self._tmp.name)
        self.db_path: Path = self.tmp_path / "query.sqlite3"
        self.store: SqliteGameStore = SqliteGameStore(self.db_path)
        self.addCleanup(self.store.close)
        self.records: dict[str, GameRecord] = _dataset()
        for record in self.records.values():
            result = self.store.save_game(record)
            if not result.ok:
                raise AssertionError(f"fixture 保存失败：{record.game_id}: {result.error}")

    def ids(self, query: GameFilter | None = None) -> list[str]:
        return [item.game_id for item in self.store.list_games(query, limit=100).items]

    def raw(self) -> sqlite3.Connection:
        connection: sqlite3.Connection = sqlite3.connect(str(self.db_path))
        connection.row_factory = sqlite3.Row
        self.addCleanup(connection.close)
        return connection


class FilterTests(_QueryCase):
    def test_default_list_is_newest_first_with_stable_semantic_fields(self) -> None:
        page = self.store.list_games()
        self.assertEqual(page.total, 6)
        self.assertEqual(page.limit, 100)
        self.assertEqual(page.offset, 0)
        self.assertEqual(
            [item.game_id for item in page.items],
            ["game-f", "game-e", "game-d", "game-c", "game-b", "game-a"],
        )
        by_id = {item.game_id: item for item in page.items}
        self.assertEqual(by_id["game-a"].outcome, HistoryOutcome.OTHER_WON)
        self.assertEqual(by_id["game-b"].outcome, HistoryOutcome.SELF_WON)
        self.assertEqual(by_id["game-c"].outcome, HistoryOutcome.NO_SALE)
        self.assertEqual(by_id["game-d"].outcome, HistoryOutcome.OTHER_WON)
        self.assertEqual(by_id["game-e"].outcome, HistoryOutcome.EXITED)
        self.assertEqual(by_id["game-f"].outcome, HistoryOutcome.SELF_WON)
        self.assertEqual(by_id["game-a"].end_kind, GameEndKind.SETTLED)
        self.assertEqual(by_id["game-a"].result, GameResult.OTHER_WON)
        self.assertEqual(by_id["game-e"].end_kind, GameEndKind.EXITED)
        self.assertIsNone(by_id["game-e"].result)
        self.assertFalse(by_id["game-e"].is_complete)
        self.assertIsNone(by_id["game-e"].settlement)
        self.assertTrue(by_id["game-c"].is_complete)
        self.assertEqual(by_id["game-c"].end_kind, GameEndKind.SETTLED)
        self.assertEqual(by_id["game-c"].result, GameResult.NO_SALE)
        assert by_id["game-c"].settlement is not None
        self.assertEqual(by_id["game-c"].settlement.winner_name, "")
        self.assertEqual(by_id["game-c"].settlement.deal_price, 0)
        self.assertEqual(by_id["game-c"].box, BoxType.PEARL_BRIGHT)
        self.assertEqual(by_id["game-c"].buff, FieldBuff.DARK)
        self.assertEqual(by_id["game-e"].box, BoxType.CORAL_MECHANICAL)
        self.assertEqual(by_id["game-e"].buff, FieldBuff.GOLD_DOUBLE)

    def test_time_filters_are_inclusive_and_support_both_endpoints(self) -> None:
        # finished: a=4:05:30, b=4:15:30, c=4:25:30, d=4:35:30, e=4:45:30, f=4:55:30
        self.assertEqual(
            self.ids(GameFilter(finished_from=_finish(20), finished_to=_finish(40))),
            ["game-e", "game-d", "game-c"],
        )
        self.assertEqual(self.ids(GameFilter(finished_to=_finish(10))), ["game-b", "game-a"])
        self.assertEqual(self.ids(GameFilter(finished_from=_finish(50))), ["game-f"])
        self.assertEqual(
            self.ids(GameFilter(finished_from=_finish(20))),
            ["game-f", "game-e", "game-d", "game-c"],
        )
        # started: 4:00, 4:10, 4:20, 4:30, 4:40, 4:50
        self.assertEqual(
            self.ids(GameFilter(started_from=_start(10), started_to=_start(30))),
            ["game-d", "game-c", "game-b"],
        )
        # 微秒边界与带偏移时区输入按同一时刻比较。
        self.assertEqual(self.ids(GameFilter(finished_to=_finish(0))), ["game-a"])
        plus_eight: timezone = timezone(timedelta(hours=8))
        self.assertEqual(
            self.ids(
                GameFilter(
                    finished_from=_finish(20).astimezone(plus_eight),
                    finished_to=_finish(40).astimezone(plus_eight),
                )
            ),
            ["game-e", "game-d", "game-c"],
        )
        self.assertEqual(
            self.ids(
                GameFilter(
                    started_from=_start(10).astimezone(plus_eight),
                    started_to=_start(30).astimezone(plus_eight),
                )
            ),
            ["game-d", "game-c", "game-b"],
        )

    def test_filters_by_venue_assistant_box_and_buff(self) -> None:
        self.assertEqual(
            self.ids(GameFilter(venue=Venue.CORAL)), ["game-e", "game-d", "game-a"]
        )
        self.assertEqual(self.ids(GameFilter(venue=Venue.SEA_SHELL)), ["game-b"])
        self.assertEqual(self.ids(GameFilter(venue=Venue.PEARL)), ["game-f", "game-c"])
        self.assertEqual(
            self.ids(GameFilter(assistant=AssistantRole.HANIYA)),
            ["game-e", "game-d", "game-a"],
        )
        self.assertEqual(
            self.ids(GameFilter(assistant=AssistantRole.ADLER)), ["game-b"]
        )
        self.assertEqual(
            self.ids(GameFilter(assistant=AssistantRole.XIAOZHI)),
            ["game-f", "game-c"],
        )
        self.assertEqual(
            self.ids(GameFilter(box=BoxType.CORAL_MECHANICAL)),
            ["game-e", "game-d", "game-a"],
        )
        self.assertEqual(
            self.ids(GameFilter(box=BoxType.SHELL_SOAKED)), ["game-b"]
        )
        self.assertEqual(
            self.ids(GameFilter(buff=FieldBuff.GOLD_DOUBLE)),
            ["game-f", "game-e", "game-a"],
        )
        self.assertEqual(self.ids(GameFilter(buff=FieldBuff.STANDARD)), ["game-b"])
        self.assertEqual(self.ids(GameFilter(buff=FieldBuff.DARK)), ["game-c"])
        self.assertEqual(
            self.ids(GameFilter(buff=FieldBuff.PURPLE_DOUBLE)), ["game-d"]
        )
        self.assertEqual(
            self.ids(
                GameFilter(
                    venue=Venue.CORAL,
                    assistant=AssistantRole.HANIYA,
                    box=BoxType.CORAL_MECHANICAL,
                    buff=FieldBuff.GOLD_DOUBLE,
                )
            ),
            ["game-e", "game-a"],
        )

    def test_filters_by_models_and_config_names(self) -> None:
        self.assertEqual(
            self.ids(GameFilter(valuation_model_id="single_cell_average")),
            ["game-e", "game-d", "game-a"],
        )
        self.assertEqual(
            self.ids(GameFilter(valuation_model_id="valuation_beta")), ["game-b"]
        )
        self.assertEqual(
            self.ids(GameFilter(valuation_model_id="valuation_gamma")),
            ["game-f", "game-c"],
        )
        self.assertEqual(
            self.ids(GameFilter(valuation_config="standard")),
            ["game-e", "game-a"],
        )
        self.assertEqual(
            self.ids(GameFilter(valuation_config="config_beta")), ["game-b"]
        )
        self.assertEqual(
            self.ids(GameFilter(valuation_config="config_gamma")),
            ["game-f", "game-c"],
        )
        self.assertEqual(
            self.ids(GameFilter(valuation_config="config_delta")), ["game-d"]
        )
        self.assertEqual(
            self.ids(GameFilter(bidding_model_id="simple_linear")),
            ["game-f", "game-e", "game-a"],
        )
        self.assertEqual(
            self.ids(GameFilter(bidding_model_id="bidding_beta")),
            ["game-d", "game-b"],
        )
        self.assertEqual(
            self.ids(GameFilter(bidding_model_id="bidding_gamma")), ["game-c"]
        )
        self.assertEqual(
            self.ids(
                GameFilter(
                    valuation_model_id="valuation_gamma",
                    bidding_model_id="simple_linear",
                )
            ),
            ["game-f"],
        )
        self.assertEqual(
            self.ids(
                GameFilter(
                    valuation_config="standard",
                    outcome=HistoryOutcome.EXITED,
                )
            ),
            ["game-e"],
        )

    def test_filters_by_outcome(self) -> None:
        self.assertEqual(
            self.ids(GameFilter(outcome=HistoryOutcome.OTHER_WON)),
            ["game-d", "game-a"],
        )
        self.assertEqual(
            self.ids(GameFilter(outcome=HistoryOutcome.SELF_WON)),
            ["game-f", "game-b"],
        )
        self.assertEqual(
            self.ids(GameFilter(outcome=HistoryOutcome.NO_SALE)), ["game-c"]
        )
        self.assertEqual(
            self.ids(GameFilter(outcome=HistoryOutcome.EXITED)), ["game-e"]
        )
        for range_filter in (
            IntRange.all(),
            IntRange.at_least(0),
            IntRange.at_most(10**9),
            IntRange.between(-10**9, 10**9),
        ):
            self.assertEqual(
                self.ids(
                    GameFilter(
                        outcome=HistoryOutcome.EXITED, deal_price=range_filter
                    )
                ),
                [],
            )
            self.assertEqual(
                self.ids(
                    GameFilter(
                        outcome=HistoryOutcome.EXITED, profit_loss=range_filter
                    )
                ),
                [],
            )
        self.assertEqual(self.store.count_games(), 6)
        self.assertEqual(self.store.count_games(GameFilter(outcome=HistoryOutcome.EXITED)), 1)

    def test_amount_ranges_are_inclusive_and_exclude_exited_nulls(self) -> None:
        self.assertEqual(
            self.ids(GameFilter(deal_price=IntRange.at_least(1_500_000))),
            ["game-f", "game-d", "game-b"],
        )
        self.assertEqual(
            self.ids(GameFilter(deal_price=IntRange.at_most(1_000_000))),
            ["game-c", "game-a"],
        )
        self.assertEqual(
            self.ids(GameFilter(deal_price=IntRange.between(1_000_000, 3_000_000))),
            ["game-d", "game-b", "game-a"],
        )
        self.assertEqual(
            self.ids(GameFilter(deal_price=IntRange.between(1_000_001, 2_999_999))),
            ["game-d"],
        )
        self.assertEqual(
            self.ids(GameFilter(actual_value=IntRange.at_least(2_000_000))),
            ["game-f", "game-b"],
        )
        self.assertEqual(
            self.ids(GameFilter(actual_value=IntRange.at_most(900_000))),
            ["game-c"],
        )
        self.assertEqual(
            self.ids(GameFilter(actual_value=IntRange.between(1_000_000, 1_400_000))),
            ["game-d", "game-a"],
        )
        self.assertEqual(
            self.ids(GameFilter(profit_loss=IntRange.at_least(0))),
            ["game-f", "game-c", "game-a"],
        )
        self.assertEqual(
            self.ids(GameFilter(profit_loss=IntRange.at_most(0))),
            ["game-d", "game-c", "game-b"],
        )
        self.assertEqual(
            self.ids(GameFilter(profit_loss=IntRange.between(-200_000, 0))),
            ["game-d", "game-c", "game-b"],
        )
        self.assertEqual(
            self.ids(GameFilter(profit_loss=IntRange.at_least(80_000))),
            ["game-f", "game-a"],
        )
        self.assertEqual(
            self.ids(GameFilter(profit_loss=IntRange.at_least(80_001))),
            ["game-f"],
        )
        self.assertEqual(
            self.ids(GameFilter(profit_loss=IntRange.at_most(-150_000))),
            ["game-d", "game-b"],
        )
        # NO_SALE 成交价 0 与收益 0 属于真实值，应能命中区间；EXITED 不被任何金额范围命中。
        self.assertIn("game-c", self.ids(GameFilter(deal_price=IntRange.at_most(0))))
        self.assertNotIn("game-e", self.ids(GameFilter(profit_loss=IntRange.at_least(-10**9))))
        self.assertEqual(
            self.ids(GameFilter(deal_price=IntRange.all())),
            ["game-f", "game-d", "game-c", "game-b", "game-a"],
        )
        self.assertEqual(
            self.ids(GameFilter(profit_loss=IntRange.all())),
            ["game-f", "game-d", "game-c", "game-b", "game-a"],
        )
        self.assertEqual(len(self.ids(GameFilter(deal_price=None))), 6)

    def test_combined_filters_and_count_agree_with_page_total(self) -> None:
        complex_filter = GameFilter(
            venue=Venue.CORAL,
            assistant=AssistantRole.HANIYA,
            box=BoxType.CORAL_MECHANICAL,
            buff=FieldBuff.GOLD_DOUBLE,
            valuation_model_id="single_cell_average",
            outcome=HistoryOutcome.OTHER_WON,
            deal_price=IntRange.between(900_000, 1_600_000),
            profit_loss=IntRange.at_least(0),
        )
        page = self.store.list_games(complex_filter)
        self.assertEqual(page.total, 1)
        self.assertEqual([item.game_id for item in page.items], ["game-a"])
        self.assertEqual(self.store.count_games(complex_filter), 1)

        no_match = GameFilter(
            venue=Venue.PEARL,
            bidding_model_id="bidding_gamma",
            outcome=HistoryOutcome.SELF_WON,
        )
        self.assertEqual(self.ids(no_match), [])
        self.assertEqual(self.store.count_games(no_match), 0)

        filters: tuple[GameFilter, ...] = (
            GameFilter(),
            GameFilter(venue=Venue.CORAL),
            GameFilter(outcome=HistoryOutcome.EXITED),
            GameFilter(deal_price=IntRange.at_least(1_500_000)),
            GameFilter(profit_loss=IntRange.at_most(0)),
            GameFilter(finished_from=_finish(20)),
            GameFilter(started_to=_start(20)),
            complex_filter,
            no_match,
        )
        for query in filters:
            page = self.store.list_games(query, limit=3, offset=0)
            self.assertEqual(page.total, self.store.count_games(query))
            self.assertLessEqual(len(page.items), page.total)


class PaginationAndValidationTests(_QueryCase):
    def test_pagination_slices(self) -> None:
        page1 = self.store.list_games(limit=2, offset=0)
        page2 = self.store.list_games(limit=2, offset=2)
        page3 = self.store.list_games(limit=2, offset=4)
        page4 = self.store.list_games(limit=2, offset=6)
        self.assertEqual([item.game_id for item in page1.items], ["game-f", "game-e"])
        self.assertEqual([item.game_id for item in page2.items], ["game-d", "game-c"])
        self.assertEqual([item.game_id for item in page3.items], ["game-b", "game-a"])
        self.assertEqual(page4.items, ())
        for page, expected_offset in zip((page1, page2, page3, page4), (0, 2, 4, 6)):
            self.assertEqual(page.total, 6)
            self.assertEqual(page.limit, 2)
            self.assertEqual(page.offset, expected_offset)
        self.assertEqual(self.store.list_games(limit=500).total, 6)

    def test_filtered_pagination_keeps_total_and_order(self) -> None:
        query = GameFilter(venue=Venue.CORAL)
        page1 = self.store.list_games(query, limit=2, offset=0)
        page2 = self.store.list_games(query, limit=2, offset=2)
        self.assertEqual([item.game_id for item in page1.items], ["game-e", "game-d"])
        self.assertEqual([item.game_id for item in page2.items], ["game-a"])
        self.assertEqual(page1.total, 3)
        self.assertEqual(page2.total, 3)

    def test_invalid_page_arguments_raise_value_error(self) -> None:
        for limit in (0, -1, 501, True, 2.5):
            with self.assertRaises(ValueError):
                self.store.list_games(limit=limit)
        for offset in (-1, True, 2.5):
            with self.assertRaises(ValueError):
                self.store.list_games(offset=offset)
        with self.assertRaises(ValueError):
            self.store.list_games(offset=2**63)
        with self.assertRaises(TypeError):
            self.store.list_games("not-a-filter")
        with self.assertRaises(TypeError):
            self.store.count_games("not-a-filter")

    def test_get_game_missing_and_empty_id(self) -> None:
        self.assertIsNone(self.store.get_game("does-not-exist"))
        with self.assertRaises(ValueError):
            self.store.get_game("")
        with self.assertRaises(ValueError):
            self.store.get_game(None)

    def test_query_does_not_modify_rows_or_ordering(self) -> None:
        raw = self.raw()
        tables: tuple[str, ...] = (
            "games",
            "game_config",
            "game_rounds",
            "round_grid_items",
            "round_infos",
            "round_actions",
            "round_players",
            "round_player_histories",
            "game_items",
        )
        before: dict[str, int] = {
            table: int(raw.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in tables
        }
        expected_order: list[str] = self.ids()
        _ = self.store.count_games(GameFilter(outcome=HistoryOutcome.EXITED))
        _ = self.store.list_games(GameFilter(venue=Venue.CORAL), limit=2, offset=1)
        _ = self.store.get_game("game-a")
        _ = self.store.item_occurrences()
        after: dict[str, int] = {
            table: int(raw.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in tables
        }
        self.assertEqual(before, after)
        self.assertEqual(self.ids(), expected_order)


class FilterValueValidationTests(unittest.TestCase):
    def test_game_filter_validation(self) -> None:
        aware: datetime = datetime(2026, 12, 20, 4, 0, tzinfo=timezone.utc)
        naive: datetime = datetime(2026, 12, 20, 4, 0)
        with self.assertRaises(ValueError):
            GameFilter(finished_from=naive)
        with self.assertRaises(ValueError):
            GameFilter(started_to=naive)
        with self.assertRaises(ValueError):
            GameFilter(finished_from=aware + timedelta(minutes=1), finished_to=aware)
        with self.assertRaises(ValueError):
            GameFilter(started_from=aware + timedelta(minutes=1), started_to=aware)
        with self.assertRaises(ValueError):
            GameFilter(valuation_model_id="")
        with self.assertRaises(ValueError):
            GameFilter(bidding_model_id="")
        with self.assertRaises(ValueError):
            GameFilter(valuation_config="")
        with self.assertRaises(ValueError):
            GameFilter(deal_price="not-range")
        with self.assertRaises(ValueError):
            GameFilter(venue="珊瑚场")

    def test_int_range_validation_and_factories(self) -> None:
        everywhere = IntRange.all()
        self.assertFalse(everywhere.has_lower)
        self.assertFalse(everywhere.has_upper)
        between = IntRange.between(-50, 100)
        self.assertTrue(between.has_lower)
        self.assertTrue(between.has_upper)
        self.assertEqual((between.lower, between.upper), (-50, 100))
        self.assertTrue(IntRange.at_least(0).has_lower)
        self.assertFalse(IntRange.at_least(0).has_upper)
        self.assertTrue(IntRange.at_most(0).has_upper)
        self.assertFalse(IntRange.at_most(0).has_lower)
        with self.assertRaises(ValueError):
            IntRange.between(5, 4)
        with self.assertRaises(ValueError):
            IntRange(lower="1")
        with self.assertRaises(ValueError):
            IntRange(has_lower=1)
        with self.assertRaises(ValueError):
            IntRange.at_least(MAX_SQLITE_INT + 1)
        with self.assertRaises(ValueError):
            IntRange.at_most(MIN_SQLITE_INT - 1)
        with self.assertRaises(ValueError):
            IntRange.between(MIN_SQLITE_INT - 1, 0)
        self.assertTrue(IntRange.at_least(MIN_SQLITE_INT).has_lower)
        self.assertTrue(IntRange.at_most(MAX_SQLITE_INT).has_upper)

    def test_page_and_occurrence_value_validation(self) -> None:
        with self.assertRaises(ValueError):
            ItemOccurrence(item_id=0, occurrence_count=1, game_count=1)
        with self.assertRaises(ValueError):
            ItemOccurrence(item_id=1, occurrence_count=0, game_count=1)
        with self.assertRaises(ValueError):
            ItemOccurrence(item_id=1, occurrence_count=1, game_count=0)
        with self.assertRaises(ValueError):
            ItemOccurrence(item_id=1, occurrence_count=1, game_count=2)
        valid = ItemOccurrence(item_id=31, occurrence_count=7, game_count=6)
        self.assertEqual(valid.occurrence_count, 7)


class ItemOccurrenceTests(_QueryCase):
    def test_occurrences_come_from_truth_grid_only_and_exclude_unknown(self) -> None:
        occurrences: tuple[ItemOccurrence, ...] = self.store.item_occurrences()
        by_id = {item.item_id: item for item in occurrences}
        # 六个夹具中 5 个正常结算局（含 NO_SALE）各有一份真值网格 31/21/11；EXITED 不贡献。
        self.assertEqual(set(by_id), {11, 21, 31})
        for item_id in (11, 21, 31):
            self.assertEqual(by_id[item_id].occurrence_count, 5)
            self.assertEqual(by_id[item_id].game_count, 5)

        duplicate_truth: tuple[GridItem, ...] = (
            GridItem(
                pos=GridPos(0, 0),
                shape=GridShape(1, 1),
                item_id=31,
                value=1,
                quality=Quality.RED,
                item_type=ItemType.ANOMALY,
            ),
            GridItem(
                pos=GridPos(0, 1),
                shape=GridShape(1, 1),
                item_id=31,
                value=1,
                quality=Quality.RED,
                item_type=ItemType.ANOMALY,
            ),
            GridItem(
                pos=GridPos(0, 2),
                shape=GridShape(1, 1),
                item_id=21,
                value=1,
                quality=Quality.WHITE,
                item_type=ItemType.FOOD,
            ),
            GridItem(display=GridPos(9, 9), quality=Quality.WHITE),
        )
        special: GameRecord = with_settlement(
            make_settled_record(
                game_id="game-occ",
                run_id="run-occurrence",
                game_index=7,
                started_at=shift_time(DEFAULT_STARTED_AT, minutes=60),
                finished_at=shift_time(DEFAULT_FINISHED_AT, minutes=60),
            ),
            SettlementObservation(
                result=GameResult.OTHER_WON,
                winner_name="我",
                deal_price=1_000_000,
                actual_value=1_080_000,
                profit_loss=80_000,
                bonus=0,
                final_grid=duplicate_truth,
            ),
        )
        self.assertTrue(self.store.save_game(special).ok)
        all_occ = {item.item_id: item for item in self.store.item_occurrences()}
        self.assertNotIn(0, all_occ)
        self.assertEqual(all_occ[31].occurrence_count, 7)
        self.assertEqual(all_occ[31].game_count, 6)
        self.assertEqual(all_occ[21].occurrence_count, 6)
        self.assertEqual(all_occ[21].game_count, 6)
        self.assertEqual(all_occ[11].occurrence_count, 5)
        self.assertEqual(all_occ[11].game_count, 5)
        self.assertEqual(
            [item.item_id for item in self.store.item_occurrences()],
            [11, 21, 31],
        )

        other_won = {
            item.item_id: item
            for item in self.store.item_occurrences(
                GameFilter(outcome=HistoryOutcome.OTHER_WON)
            )
        }
        self.assertEqual(other_won[31].occurrence_count, 4)
        self.assertEqual(other_won[31].game_count, 3)
        self.assertEqual(other_won[21].occurrence_count, 3)
        self.assertEqual(other_won[11].occurrence_count, 2)

        exited_only = self.store.item_occurrences(
            GameFilter(outcome=HistoryOutcome.EXITED)
        )
        self.assertEqual(exited_only, ())
        coral_only = {
            item.item_id: item
            for item in self.store.item_occurrences(GameFilter(venue=Venue.CORAL))
        }
        # CORAL 包含 a、d 两个原结算局 + 新增 game-occ（2 件 31）+ e 退出局；退出局无真值。
        self.assertEqual(coral_only[31].occurrence_count, 4)
        self.assertEqual(coral_only[31].game_count, 3)

    def test_unknown_item_id_zero_is_excluded_even_if_in_truth(self) -> None:
        record: GameRecord = make_settled_record(game_id="game-only-unknown")
        settlement = record.settlement
        assert settlement is not None
        only_unknown = (
            GridItem(display=GridPos(0, 0), quality=Quality.WHITE),
            GridItem(display=GridPos(0, 1), quality=Quality.BLUE),
        )
        record = with_settlement(
            record, replace(settlement, final_grid=only_unknown)
        )
        self.assertTrue(self.store.save_game(record).ok)
        # 其余夹具仍有已知 item；新增局不贡献 0，也不改变 11/21/31 的计数。
        occurrences = {item.item_id: item for item in self.store.item_occurrences()}
        self.assertNotIn(0, occurrences)
        self.assertEqual(occurrences[31].occurrence_count, 5)


class CorruptDataTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path: Path = Path(self._tmp.name)

    def _new_store(self, path: Path) -> SqliteGameStore:
        store: SqliteGameStore = SqliteGameStore(path)
        self.addCleanup(store.close)
        return store

    def test_unknown_enum_in_config_fails_list_and_detail(self) -> None:
        db_path: Path = self.tmp_path / "bad-enum.sqlite3"
        store = self._new_store(db_path)
        record: GameRecord = make_settled_record()
        self.assertTrue(store.save_game(record).ok)
        raw: sqlite3.Connection = sqlite3.connect(str(db_path))
        raw.execute(
            "UPDATE game_config SET venue = '不存在的场地' WHERE game_id = ?",
            (record.game_id,),
        )
        raw.commit()
        raw.close()
        with self.assertRaises(StorageDataError) as listing:
            store.list_games()
        self.assertIn("venue", str(listing.exception))
        with self.assertRaises(StorageDataError):
            store.get_game(record.game_id)

    def test_unknown_enum_in_round_fails_detail_only(self) -> None:
        db_path: Path = self.tmp_path / "bad-round-enum.sqlite3"
        store = self._new_store(db_path)
        record: GameRecord = make_settled_record()
        self.assertTrue(store.save_game(record).ok)
        raw: sqlite3.Connection = sqlite3.connect(str(db_path))
        raw.execute(
            "UPDATE game_rounds SET decision_mode = 'bogus_mode' "
            "WHERE game_id = ? AND round_no = 1",
            (record.game_id,),
        )
        raw.commit()
        raw.close()
        self.assertEqual(store.count_games(), 1)  # 摘要不读该列
        with self.assertRaises(StorageDataError) as caught:
            store.get_game(record.game_id)
        self.assertIn("decision_mode", str(caught.exception))
        self.assertIn("bogus_mode", str(caught.exception))

    def test_missing_middle_child_row_fails_via_sequence_gap(self) -> None:
        db_path: Path = self.tmp_path / "gap.sqlite3"
        store = self._new_store(db_path)
        record: GameRecord = make_settled_record()
        self.assertTrue(store.save_game(record).ok)
        raw: sqlite3.Connection = sqlite3.connect(str(db_path))
        raw.execute(
            "DELETE FROM round_grid_items "
            "WHERE game_id = ? AND round_no = 1 AND seq = 1",
            (record.game_id,),
        )
        raw.commit()
        raw.close()
        with self.assertRaises(StorageDataError) as caught:
            store.get_game(record.game_id)
        self.assertIn("顺序号", str(caught.exception))

    def test_extra_payload_on_scalar_info_is_rejected(self) -> None:
        db_path: Path = self.tmp_path / "info-extra.sqlite3"
        store = self._new_store(db_path)
        record: GameRecord = make_settled_record()
        self.assertTrue(store.save_game(record).ok)
        raw: sqlite3.Connection = sqlite3.connect(str(db_path))
        raw.execute(
            "UPDATE round_infos SET value = 123 WHERE game_id = ? "
            "AND round_no = 1 AND seq = 1",
            (record.game_id,),
        )
        raw.commit()
        raw.close()
        with self.assertRaises(StorageDataError):
            store.get_game(record.game_id)

    def test_missing_player_history_row_is_rejected(self) -> None:
        db_path: Path = self.tmp_path / "missing-history.sqlite3"
        store = self._new_store(db_path)
        record: GameRecord = make_settled_record()
        self.assertTrue(store.save_game(record).ok)
        raw: sqlite3.Connection = sqlite3.connect(str(db_path))
        raw.execute(
            "DELETE FROM round_player_histories WHERE game_id = ? "
            "AND round_no = 2 AND player_index = 1 AND history_round = 6",
            (record.game_id,),
        )
        raw.commit()
        raw.close()
        with self.assertRaises(StorageDataError):
            store.get_game(record.game_id)

    def test_missing_game_config_is_not_silently_hidden_from_list(self) -> None:
        db_path: Path = self.tmp_path / "missing-config.sqlite3"
        store = self._new_store(db_path)
        record: GameRecord = make_settled_record(game_id="game-no-config")
        self.assertTrue(store.save_game(record).ok)
        raw: sqlite3.Connection = sqlite3.connect(str(db_path))
        raw.execute("DELETE FROM game_config WHERE game_id = ?", (record.game_id,))
        raw.commit()
        raw.close()
        with self.assertRaises(StorageDataError):
            store.list_games()
        with self.assertRaises(StorageDataError):
            store.count_games()
        with self.assertRaises(StorageDataError):
            store.item_occurrences()
        with self.assertRaises(StorageDataError):
            store.get_game(record.game_id)


if __name__ == "__main__":
    unittest.main()
