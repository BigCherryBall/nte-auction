"""P6 对局数据应用层测试：本地日期→UTC、筛选构建、整数解析与只读查询服务。

全部服务测试使用真实 ``SqliteGameStore``（临时目录 SQLite 文件）与真实
``GameRecord``；不触碰 ``data/`` 真实历史库，不依赖游戏或 Qt。
"""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from nte_auction.app.history import (
    HistoryFilterDraft,
    HistoryFilterError,
    HistoryPageResult,
    HistoryReader,
    HistoryService,
    IntDraft,
    build_game_filter,
    local_date_to_utc_bounds,
    parse_optional_int,
    resolve_local_timezone,
)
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
    SqliteGameStore,
    StorageDataError,
)
from tests.history_ui_test_helpers import (
    GAME_A,
    GAME_B,
    GAME_C,
    GAME_D,
    GAME_E,
    LOCAL_TZ,
    MAIN_RESULT_ORDER,
    build_main_dataset,
    build_pagination_dataset,
    save_records,
)
from tests.storage_test_helpers import expected_canonical

UTC = timezone.utc


def _page_ids(page: GamePage) -> list[str]:
    return [summary.game_id for summary in page.items]


def _occurrence_rows(
    occurrences: tuple[ItemOccurrence, ...],
) -> list[tuple[int, int, int]]:
    return [
        (item.item_id, item.occurrence_count, item.game_count)
        for item in occurrences
    ]


class _FaultyReader:
    """可定向注入故障的只读替身：未注入故障的调用委托给真实 store。"""

    _inner: HistoryReader
    _fail_list: bool
    _fail_occurrences: bool
    _fail_detail: bool

    def __init__(
        self,
        inner: HistoryReader,
        *,
        fail_list: bool = False,
        fail_occurrences: bool = False,
        fail_detail: bool = False,
    ) -> None:
        self._inner = inner
        self._fail_list = fail_list
        self._fail_occurrences = fail_occurrences
        self._fail_detail = fail_detail

    def list_games(
        self, query: GameFilter | None, *, limit: int, offset: int
    ) -> GamePage:
        if self._fail_list:
            raise StorageDataError("模拟列表坏数据")
        return self._inner.list_games(query, limit=limit, offset=offset)

    def get_game(self, game_id: str) -> GameRecord | None:
        if self._fail_detail:
            raise StorageDataError("模拟详情坏数据")
        return self._inner.get_game(game_id)

    def item_occurrences(
        self, query: GameFilter | None
    ) -> tuple[ItemOccurrence, ...]:
        if self._fail_occurrences:
            raise StorageDataError("模拟藏品统计坏数据")
        return self._inner.item_occurrences(query)


class _RecordingReader:
    """只实现协议三方法的记录替身（没有 count_games），验证服务只走只读接口。"""

    _inner: HistoryReader
    list_calls: list[tuple[GameFilter | None, int, int]]
    occurrence_calls: list[GameFilter | None]
    detail_calls: list[str]

    def __init__(self, inner: HistoryReader) -> None:
        self._inner = inner
        self.list_calls = []
        self.occurrence_calls = []
        self.detail_calls = []

    def list_games(
        self, query: GameFilter | None, *, limit: int, offset: int
    ) -> GamePage:
        self.list_calls.append((query, limit, offset))
        return self._inner.list_games(query, limit=limit, offset=offset)

    def get_game(self, game_id: str) -> GameRecord | None:
        self.detail_calls.append(game_id)
        return self._inner.get_game(game_id)

    def item_occurrences(
        self, query: GameFilter | None
    ) -> tuple[ItemOccurrence, ...]:
        self.occurrence_calls.append(query)
        return self._inner.item_occurrences(query)


class TestLocalDateBounds(unittest.TestCase):
    """本地自然日闭区间 → UTC aware 边界。"""

    def test_plus8_day_bounds_exact(self) -> None:
        tz: timezone = timezone(timedelta(hours=8))
        start, end = local_date_to_utc_bounds(date(2026, 12, 20), tz)
        self.assertEqual(start, datetime(2026, 12, 19, 16, 0, 0, tzinfo=UTC))
        self.assertEqual(end, datetime(2026, 12, 20, 15, 59, 59, 999999, tzinfo=UTC))
        self.assertIsNotNone(start.tzinfo)
        self.assertIsNotNone(end.tzinfo)
        self.assertEqual(start.utcoffset(), timedelta(0))
        self.assertEqual(end.utcoffset(), timedelta(0))
        self.assertLess(start, end)
        self.assertEqual(end - start, timedelta(days=1) - timedelta(microseconds=1))

    def test_consecutive_days_are_contiguous_and_inclusive(self) -> None:
        tz: timezone = timezone(timedelta(hours=8))
        start_19, end_19 = local_date_to_utc_bounds(date(2026, 12, 19), tz)
        start_20, end_20 = local_date_to_utc_bounds(date(2026, 12, 20), tz)
        start_21, end_21 = local_date_to_utc_bounds(date(2026, 12, 21), tz)
        self.assertEqual(start_19, datetime(2026, 12, 18, 16, 0, tzinfo=UTC))
        self.assertEqual(end_19, datetime(2026, 12, 19, 15, 59, 59, 999999, tzinfo=UTC))
        self.assertEqual(start_20, end_19 + timedelta(microseconds=1))
        self.assertEqual(start_21, end_20 + timedelta(microseconds=1))
        self.assertEqual(end_21, datetime(2026, 12, 21, 15, 59, 59, 999999, tzinfo=UTC))
        self.assertEqual(end_20.microsecond, 999999)
        self.assertEqual(end_20.second, 59)

    def test_other_offsets_respected(self) -> None:
        utc_start, utc_end = local_date_to_utc_bounds(
            date(2026, 12, 20), timezone.utc
        )
        self.assertEqual(utc_start, datetime(2026, 12, 20, 0, 0, tzinfo=UTC))
        self.assertEqual(utc_end, datetime(2026, 12, 20, 23, 59, 59, 999999, tzinfo=UTC))
        minus5: timezone = timezone(timedelta(hours=-5))
        west_start, west_end = local_date_to_utc_bounds(date(2026, 12, 20), minus5)
        self.assertEqual(west_start, datetime(2026, 12, 20, 5, 0, tzinfo=UTC))
        self.assertEqual(west_end, datetime(2026, 12, 21, 4, 59, 59, 999999, tzinfo=UTC))

    def test_default_local_tz_uses_current_system_offset(self) -> None:
        zone: timezone = resolve_local_timezone()
        bounds: tuple[datetime, datetime] = local_date_to_utc_bounds(date(2026, 12, 20))
        expected_start: datetime = datetime.combine(
            date(2026, 12, 20), time.min, tzinfo=zone
        ).astimezone(UTC)
        expected_end: datetime = datetime.combine(
            date(2026, 12, 20), time.max, tzinfo=zone
        ).astimezone(UTC)
        self.assertEqual(bounds[0], expected_start)
        self.assertEqual(bounds[1], expected_end)
        self.assertIsNotNone(resolve_local_timezone(zone))

    def test_datetime_rejected_as_date(self) -> None:
        with self.assertRaises(HistoryFilterError) as context:
            local_date_to_utc_bounds(
                datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
            )
        self.assertEqual(context.exception.field, "date")
        self.assertIn("日期", str(context.exception))


class TestParseOptionalInt(unittest.TestCase):
    """界面整数文本解析：空=未设置；非法/越界报字段错误；不静默截断。"""

    def test_empty_or_whitespace_is_unset(self) -> None:
        for text in ("", "   ", "\t\n", "  "):
            parsed: IntDraft = parse_optional_int(
                text, field="deal_price_min", label="成交价最小值"
            )
            self.assertFalse(parsed.has_value)
            self.assertEqual(parsed.value, 0)
            self.assertEqual(parsed, IntDraft.unset())

    def test_zero_is_a_real_value_not_unset(self) -> None:
        parsed: IntDraft = parse_optional_int(
            "0", field="profit_loss_min", label="收益最小值"
        )
        self.assertTrue(parsed.has_value)
        self.assertEqual(parsed.value, 0)
        self.assertNotEqual(parsed, IntDraft.unset())

    def test_valid_integer_forms(self) -> None:
        cases: tuple[tuple[str, int], ...] = (
            ("123", 123),
            (" 123 ", 123),
            ("+45", 45),
            ("-200000", -200000),
            ("0012", 12),
            ("-0", 0),
            ("9000000", 9000000),
        )
        for text, expected in cases:
            parsed: IntDraft = parse_optional_int(
                text, field="profit_loss_min", label="收益最小值"
            )
            self.assertTrue(parsed.has_value, text)
            self.assertEqual(parsed.value, expected, text)

    def test_invalid_texts_are_field_errors(self) -> None:
        for text in ("12.5", "abc", "1,000", "1_000", "1e5", "１２３", "0x10", "--1", "+", "-", "1 000"):
            with self.subTest(text=text):
                with self.assertRaises(HistoryFilterError) as context:
                    parse_optional_int(
                        text, field="deal_price_min", label="成交价最小值"
                    )
                error: HistoryFilterError = context.exception
                self.assertEqual(error.field, "deal_price_min")
                self.assertEqual(error.label, "成交价最小值")
                self.assertIn("整数", error.detail)
                self.assertTrue(str(error).startswith("成交价最小值："))
                self.assertIsInstance(error, ValueError)

    def test_negative_rejected_only_when_disallowed(self) -> None:
        with self.assertRaises(HistoryFilterError) as context:
            parse_optional_int(
                "-1",
                field="deal_price_min",
                label="成交价最小值",
                allow_negative=False,
            )
        self.assertIn("不能为负数", str(context.exception))
        zero: IntDraft = parse_optional_int(
            "0", field="deal_price_min", label="成交价最小值", allow_negative=False
        )
        self.assertTrue(zero.has_value)
        self.assertEqual(zero.value, 0)
        negative: IntDraft = parse_optional_int(
            "-150000", field="profit_loss_min", label="收益最小值"
        )
        self.assertTrue(negative.has_value)
        self.assertEqual(negative.value, -150000)

    def test_sqlite_64bit_range_enforced_without_truncation(self) -> None:
        maximum: IntDraft = parse_optional_int(
            str(MAX_SQLITE_INT), field="profit_loss_max", label="收益最大值"
        )
        self.assertEqual(maximum.value, MAX_SQLITE_INT)
        minimum: IntDraft = parse_optional_int(
            str(MIN_SQLITE_INT), field="profit_loss_min", label="收益最小值"
        )
        self.assertEqual(minimum.value, MIN_SQLITE_INT)
        for text in (str(MAX_SQLITE_INT + 1), str(MIN_SQLITE_INT - 1), "9" * 30):
            with self.subTest(text=text):
                with self.assertRaises(HistoryFilterError) as context:
                    parse_optional_int(
                        text, field="profit_loss_max", label="收益最大值"
                    )
                self.assertEqual(context.exception.field, "profit_loss_max")
                self.assertIn("64 位", str(context.exception))
        with self.assertRaises(HistoryFilterError) as negative_context:
            parse_optional_int(
                str(MIN_SQLITE_INT),
                field="deal_price_min",
                label="成交价最小值",
                allow_negative=False,
            )
        self.assertIn("不能为负数", str(negative_context.exception))

    def test_int_draft_helpers(self) -> None:
        self.assertEqual(IntDraft.of(0), IntDraft(value=0, has_value=True))
        self.assertEqual(IntDraft.unset(), IntDraft(value=0, has_value=False))


class TestBuildGameFilter(unittest.TestCase):
    """表单草稿 → GameFilter（纯函数，不访问存储）。"""

    def assertFilterError(
        self, draft: HistoryFilterDraft, *, field: str, label_fragment: str
    ) -> HistoryFilterError:
        with self.assertRaises(HistoryFilterError) as context:
            build_game_filter(draft, local_tz=LOCAL_TZ)
        error: HistoryFilterError = context.exception
        self.assertEqual(error.field, field)
        self.assertIn(label_fragment, error.label)
        return error

    def test_empty_draft_is_all_unrestricted(self) -> None:
        query: GameFilter = build_game_filter(HistoryFilterDraft.empty(), local_tz=LOCAL_TZ)
        self.assertEqual(query, GameFilter())
        self.assertIsNone(query.started_from)
        self.assertIsNone(query.started_to)
        self.assertIsNone(query.finished_from)
        self.assertIsNone(query.finished_to)
        self.assertIsNone(query.deal_price)
        self.assertIsNone(query.actual_value)
        self.assertIsNone(query.profit_loss)
        self.assertIsNone(query.outcome)
        self.assertIsNone(query.valuation_model_id)

    def test_same_day_envelope_is_closed_local_day(self) -> None:
        draft: HistoryFilterDraft = replace(
            HistoryFilterDraft.empty(),
            finished_from=date(2026, 12, 20),
            finished_to=date(2026, 12, 20),
        )
        query: GameFilter = build_game_filter(draft, local_tz=LOCAL_TZ)
        self.assertEqual(query.finished_from, datetime(2026, 12, 19, 16, 0, tzinfo=UTC))
        self.assertEqual(
            query.finished_to, datetime(2026, 12, 20, 15, 59, 59, 999999, tzinfo=UTC)
        )
        self.assertIsNone(query.started_from)
        self.assertIsNone(query.started_to)

    def test_single_sided_date_filters(self) -> None:
        from_only: GameFilter = build_game_filter(
            replace(
                HistoryFilterDraft.empty(),
                finished_from=date(2026, 12, 20),
                started_from=date(2026, 12, 21),
            ),
            local_tz=LOCAL_TZ,
        )
        self.assertEqual(from_only.finished_from, datetime(2026, 12, 19, 16, 0, tzinfo=UTC))
        self.assertIsNone(from_only.finished_to)
        self.assertEqual(from_only.started_from, datetime(2026, 12, 20, 16, 0, tzinfo=UTC))
        self.assertIsNone(from_only.started_to)

        to_only: GameFilter = build_game_filter(
            replace(
                HistoryFilterDraft.empty(),
                finished_to=date(2026, 12, 20),
                started_to=date(2026, 12, 21),
            ),
            local_tz=LOCAL_TZ,
        )
        self.assertIsNone(to_only.finished_from)
        self.assertEqual(
            to_only.finished_to, datetime(2026, 12, 20, 15, 59, 59, 999999, tzinfo=UTC)
        )
        self.assertIsNone(to_only.started_from)
        self.assertEqual(
            to_only.started_to, datetime(2026, 12, 21, 15, 59, 59, 999999, tzinfo=UTC)
        )

    def test_multi_day_envelope_includes_both_ends(self) -> None:
        draft: HistoryFilterDraft = replace(
            HistoryFilterDraft.empty(),
            finished_from=date(2026, 12, 19),
            finished_to=date(2026, 12, 21),
            started_from=date(2026, 12, 18),
            started_to=date(2026, 12, 22),
        )
        query: GameFilter = build_game_filter(draft, local_tz=LOCAL_TZ)
        self.assertEqual(query.finished_from, datetime(2026, 12, 18, 16, 0, tzinfo=UTC))
        self.assertEqual(
            query.finished_to, datetime(2026, 12, 21, 15, 59, 59, 999999, tzinfo=UTC)
        )
        self.assertEqual(query.started_from, datetime(2026, 12, 17, 16, 0, tzinfo=UTC))
        self.assertEqual(
            query.started_to, datetime(2026, 12, 22, 15, 59, 59, 999999, tzinfo=UTC)
        )
        for value in (
            query.finished_from,
            query.finished_to,
            query.started_from,
            query.started_to,
        ):
            self.assertIsNotNone(value)
            if value is not None:
                self.assertIsNotNone(value.tzinfo)
                self.assertEqual(value.utcoffset(), timedelta(0))

    def test_from_after_to_is_field_error(self) -> None:
        error: HistoryFilterError = self.assertFilterError(
            replace(
                HistoryFilterDraft.empty(),
                finished_from=date(2026, 12, 21),
                finished_to=date(2026, 12, 20),
            ),
            field="finished_from",
            label_fragment="完成日期",
        )
        self.assertIn("不能晚于", error.detail)
        self.assertIn("完成日期", str(error))
        started_error: HistoryFilterError = self.assertFilterError(
            replace(
                HistoryFilterDraft.empty(),
                started_from=date(2026, 12, 22),
                started_to=date(2026, 12, 21),
            ),
            field="started_from",
            label_fragment="开始日期",
        )
        self.assertIn("不能晚于", started_error.detail)

    def test_enums_and_models_map_to_filter(self) -> None:
        draft: HistoryFilterDraft = replace(
            HistoryFilterDraft.empty(),
            venue=Venue.PEARL,
            assistant=AssistantRole.XIAOZHI,
            box=BoxType.PEARL_BRIGHT,
            buff=FieldBuff.DARK,
            valuation_model_id="valuation_beta",
            valuation_config="config_beta",
            bidding_model_id="bidding_beta",
            outcome=HistoryOutcome.NO_SALE,
        )
        query: GameFilter = build_game_filter(draft, local_tz=LOCAL_TZ)
        self.assertIs(query.venue, Venue.PEARL)
        self.assertIs(query.assistant, AssistantRole.XIAOZHI)
        self.assertIs(query.box, BoxType.PEARL_BRIGHT)
        self.assertIs(query.buff, FieldBuff.DARK)
        self.assertEqual(query.valuation_model_id, "valuation_beta")
        self.assertEqual(query.valuation_config, "config_beta")
        self.assertEqual(query.bidding_model_id, "bidding_beta")
        self.assertIs(query.outcome, HistoryOutcome.NO_SALE)

    def test_whitespace_model_text_means_unrestricted(self) -> None:
        draft: HistoryFilterDraft = replace(
            HistoryFilterDraft.empty(),
            valuation_model_id="   ",
            valuation_config="",
            bidding_model_id="\t",
        )
        query: GameFilter = build_game_filter(draft, local_tz=LOCAL_TZ)
        self.assertIsNone(query.valuation_model_id)
        self.assertIsNone(query.valuation_config)
        self.assertIsNone(query.bidding_model_id)

    def test_ranges_closed_and_zero_endpoints(self) -> None:
        both: GameFilter = build_game_filter(
            replace(
                HistoryFilterDraft.empty(),
                deal_price_min=IntDraft.of(1_000_000),
                deal_price_max=IntDraft.of(1_500_000),
            ),
            local_tz=LOCAL_TZ,
        )
        self.assertEqual(both.deal_price, IntRange.between(1_000_000, 1_500_000))
        self.assertIsNone(both.actual_value)
        self.assertIsNone(both.profit_loss)

        min_only: GameFilter = build_game_filter(
            replace(HistoryFilterDraft.empty(), actual_value_min=IntDraft.of(0)),
            local_tz=LOCAL_TZ,
        )
        self.assertEqual(min_only.actual_value, IntRange.at_least(0))
        self.assertIsNone(min_only.deal_price)

        max_only: GameFilter = build_game_filter(
            replace(HistoryFilterDraft.empty(), profit_loss_max=IntDraft.of(0)),
            local_tz=LOCAL_TZ,
        )
        self.assertEqual(max_only.profit_loss, IntRange.at_most(0))
        self.assertIsNone(max_only.actual_value)

        equal_ends: GameFilter = build_game_filter(
            replace(
                HistoryFilterDraft.empty(),
                profit_loss_min=IntDraft.of(-200_000),
                profit_loss_max=IntDraft.of(-200_000),
            ),
            local_tz=LOCAL_TZ,
        )
        self.assertEqual(equal_ends.profit_loss, IntRange.between(-200_000, -200_000))

    def test_unset_draft_ints_do_not_create_ranges(self) -> None:
        draft: HistoryFilterDraft = HistoryFilterDraft(
            deal_price_min=IntDraft(value=0, has_value=False),
            deal_price_max=IntDraft(value=0, has_value=False),
        )
        query: GameFilter = build_game_filter(draft, local_tz=LOCAL_TZ)
        self.assertIsNone(query.deal_price)
        self.assertIsNone(query.actual_value)
        self.assertIsNone(query.profit_loss)

    def test_negative_profit_allowed(self) -> None:
        query: GameFilter = build_game_filter(
            replace(
                HistoryFilterDraft.empty(),
                profit_loss_min=IntDraft.of(-200_000),
                profit_loss_max=IntDraft.of(-150_000),
            ),
            local_tz=LOCAL_TZ,
        )
        self.assertEqual(query.profit_loss, IntRange.between(-200_000, -150_000))

    def test_negative_deal_and_actual_rejected(self) -> None:
        deal_error: HistoryFilterError = self.assertFilterError(
            replace(HistoryFilterDraft.empty(), deal_price_min=IntDraft.of(-1)),
            field="deal_price_min",
            label_fragment="成交价最小值",
        )
        self.assertIn("不能为负数", deal_error.detail)
        max_error: HistoryFilterError = self.assertFilterError(
            replace(HistoryFilterDraft.empty(), actual_value_max=IntDraft.of(-5)),
            field="actual_value_max",
            label_fragment="实际价值最大值",
        )
        self.assertIn("不能为负数", max_error.detail)

    def test_min_greater_than_max_errors_for_all_ranges(self) -> None:
        cases: tuple[tuple[str, str, HistoryFilterDraft], ...] = (
            (
                "deal_price",
                "成交价范围",
                replace(
                    HistoryFilterDraft.empty(),
                    deal_price_min=IntDraft.of(2_000_000),
                    deal_price_max=IntDraft.of(1_000_000),
                ),
            ),
            (
                "actual_value",
                "实际价值范围",
                replace(
                    HistoryFilterDraft.empty(),
                    actual_value_min=IntDraft.of(1),
                    actual_value_max=IntDraft.of(0),
                ),
            ),
            (
                "profit_loss",
                "收益范围",
                replace(
                    HistoryFilterDraft.empty(),
                    profit_loss_min=IntDraft.of(100),
                    profit_loss_max=IntDraft.of(-100),
                ),
            ),
        )
        for field, label_fragment, draft in cases:
            with self.subTest(field=field):
                error: HistoryFilterError = self.assertFilterError(
                    draft, field=field, label_fragment=label_fragment
                )
                self.assertIn("最小值不能大于最大值", error.detail)

    def test_sqlite_range_checked_at_range_build(self) -> None:
        too_big: HistoryFilterError = self.assertFilterError(
            replace(
                HistoryFilterDraft.empty(),
                deal_price_min=IntDraft.of(MAX_SQLITE_INT + 1),
            ),
            field="deal_price_min",
            label_fragment="成交价最小值",
        )
        self.assertIn("64 位", too_big.detail)
        too_small: HistoryFilterError = self.assertFilterError(
            replace(
                HistoryFilterDraft.empty(),
                profit_loss_max=IntDraft.of(MIN_SQLITE_INT - 1),
            ),
            field="profit_loss_max",
            label_fragment="收益最大值",
        )
        self.assertIn("64 位", too_small.detail)
        allowed: GameFilter = build_game_filter(
            replace(
                HistoryFilterDraft.empty(),
                profit_loss_min=IntDraft.of(MIN_SQLITE_INT),
                deal_price_max=IntDraft.of(MAX_SQLITE_INT),
            ),
            local_tz=LOCAL_TZ,
        )
        self.assertEqual(allowed.profit_loss, IntRange.at_least(MIN_SQLITE_INT))
        self.assertEqual(allowed.deal_price, IntRange.at_most(MAX_SQLITE_INT))


class TestHistoryService(unittest.TestCase):
    """只读服务：真实临时 SQLite + 真实 GameRecord 的查询/分页/详情/统计与异常。"""

    catalog: JsonCatalog
    service: HistoryService
    store: SqliteGameStore
    records: tuple[GameRecord, ...]
    database_path: Path

    def setUp(self) -> None:
        temporary: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database_path: Path = Path(temporary.name) / "history.sqlite3"
        self.store: SqliteGameStore = SqliteGameStore(self.database_path)
        self.addCleanup(self.store.close)
        self.records: tuple[GameRecord, ...] = build_main_dataset()
        save_records(self.store, self.records)
        self.catalog = JsonCatalog.load_default()
        self.service = HistoryService(self.store, self.catalog, local_tz=LOCAL_TZ)

    def _query_ids(
        self,
        draft: HistoryFilterDraft,
        *,
        service: HistoryService | None = None,
    ) -> list[str]:
        active: HistoryService = self.service if service is None else service
        result: HistoryPageResult = active.query(draft, page_index=0, page_size=20)
        self.assertEqual(result.page.total, len(result.page.items))
        self.assertEqual(result.filter, active.build_game_filter(draft))
        return _page_ids(result.page)

    # ---- 基本查询/分页/统计

    def test_query_page_default_order_total_and_occurrences(self) -> None:
        result: HistoryPageResult = self.service.query_page(
            GameFilter(), page_index=0, page_size=20
        )
        self.assertEqual(result.filter, GameFilter())
        self.assertEqual(result.page.total, 5)
        self.assertEqual(result.page.limit, 20)
        self.assertEqual(result.page.offset, 0)
        self.assertEqual(_page_ids(result.page), list(MAIN_RESULT_ORDER))
        self.assertEqual(
            _occurrence_rows(result.occurrences),
            [(11, 4, 4), (21, 4, 4), (31, 4, 4), (999, 1, 1)],
        )
        self.assertEqual(self.service.catalog, self.catalog)
        self.assertEqual(self.service.local_tz, LOCAL_TZ)
        self.assertEqual(self.service.item_occurrences(None), result.occurrences)

    def test_empty_library_returns_empty_page_not_error(self) -> None:
        temporary: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        empty_store: SqliteGameStore = SqliteGameStore(
            Path(temporary.name) / "empty.sqlite3"
        )
        self.addCleanup(empty_store.close)
        service: HistoryService = HistoryService(
            empty_store, self.catalog, local_tz=LOCAL_TZ
        )
        result: HistoryPageResult = service.query_page(
            GameFilter(), page_index=0, page_size=20
        )
        self.assertEqual(result.page.total, 0)
        self.assertEqual(result.page.items, ())
        self.assertEqual(result.occurrences, ())
        self.assertEqual(_page_ids(result.page), [])
        by_draft: HistoryPageResult = service.query(
            HistoryFilterDraft.empty(), page_index=0, page_size=20
        )
        self.assertEqual(by_draft.page.total, 0)
        self.assertIsNone(service.get_game("game-not-exist"))
        self.assertEqual(service.item_occurrences(GameFilter()), ())
        self.assertEqual(service.item_name(999), "#999 未知藏品")

    def test_item_name_known_unknown_and_zero(self) -> None:
        first_item: CatalogItem = self.catalog.items[0]
        self.assertEqual(self.service.item_name(first_item.item_id), first_item.name)
        self.assertEqual(self.service.item_name(999), "#999 未知藏品")
        self.assertEqual(self.service.item_name(0), "未知藏品")
        with self.assertRaises(ValueError):
            self.service.item_name(True)

    def test_pagination_boundaries(self) -> None:
        page0: HistoryPageResult = self.service.query_page(
            GameFilter(), page_index=0, page_size=2
        )
        self.assertEqual(_page_ids(page0.page), [GAME_C, GAME_B])
        self.assertEqual((page0.page.total, page0.page.limit, page0.page.offset), (5, 2, 0))
        self.assertEqual(len(page0.occurrences), 4)

        page1: HistoryPageResult = self.service.query_page(
            GameFilter(), page_index=1, page_size=2
        )
        self.assertEqual(_page_ids(page1.page), [GAME_A, GAME_E])
        self.assertEqual((page1.page.total, page1.page.offset), (5, 2))
        self.assertEqual(page1.occurrences, page0.occurrences)

        page2: HistoryPageResult = self.service.query_page(
            GameFilter(), page_index=2, page_size=2
        )
        self.assertEqual(_page_ids(page2.page), [GAME_D])
        self.assertEqual(page2.page.offset, 4)

        beyond: HistoryPageResult = self.service.query_page(
            GameFilter(), page_index=3, page_size=2
        )
        self.assertEqual(beyond.page.items, ())
        self.assertEqual(beyond.page.total, 5)
        self.assertEqual(beyond.page.offset, 6)
        self.assertEqual(_occurrence_rows(beyond.occurrences), _occurrence_rows(page0.occurrences))

        empty_page: HistoryPageResult = self.service.query_page(
            GameFilter(outcome=HistoryOutcome.NO_SALE, venue=Venue.CORAL),
            page_index=0,
            page_size=2,
        )
        self.assertEqual(empty_page.page.total, 0)
        self.assertEqual(empty_page.page.items, ())
        self.assertEqual(empty_page.occurrences, ())

    def test_invalid_page_arguments_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.service.list_page(GameFilter(), page_index=-1, page_size=20)
        with self.assertRaises(ValueError):
            self.service.list_page(GameFilter(), page_index=0, page_size=0)
        with self.assertRaises(ValueError):
            self.service.list_page(GameFilter(), page_index=0, page_size=MAX_PAGE_SIZE + 1)
        allowed: GamePage = self.service.list_page(
            GameFilter(), page_index=0, page_size=MAX_PAGE_SIZE
        )
        self.assertEqual(allowed.limit, MAX_PAGE_SIZE)
        self.assertEqual(allowed.total, 5)

    def test_query_page_uses_same_filter_for_list_and_occurrences(self) -> None:
        recording: _RecordingReader = _RecordingReader(self.store)
        service: HistoryService = HistoryService(
            recording, self.catalog, local_tz=LOCAL_TZ
        )
        query: GameFilter = GameFilter(
            outcome=HistoryOutcome.OTHER_WON,
            profit_loss=IntRange.between(0, 1_000_000),
        )
        result: HistoryPageResult = service.query_page(query, page_index=0, page_size=20)
        self.assertEqual(_page_ids(result.page), [GAME_A])
        self.assertEqual(recording.list_calls, [(query, 20, 0)])
        self.assertEqual(recording.occurrence_calls, [query])
        self.assertEqual(result.occurrences, self.store.item_occurrences(query))
        self.assertFalse(hasattr(recording, "count_games"))

    # ---- 各筛选项

    def test_outcome_filters(self) -> None:
        cases: tuple[tuple[HistoryOutcome, list[str]], ...] = (
            (HistoryOutcome.OTHER_WON, [GAME_A, GAME_D]),
            (HistoryOutcome.SELF_WON, [GAME_B]),
            (HistoryOutcome.NO_SALE, [GAME_C]),
            (HistoryOutcome.EXITED, [GAME_E]),
        )
        for outcome, expected in cases:
            with self.subTest(outcome=outcome):
                draft: HistoryFilterDraft = replace(
                    HistoryFilterDraft.empty(), outcome=outcome
                )
                self.assertEqual(self._query_ids(draft), expected)

    def test_venue_and_assistant_filters(self) -> None:
        venue_cases: tuple[tuple[Venue, list[str]], ...] = (
            (Venue.CORAL, [GAME_B, GAME_A, GAME_E]),
            (Venue.SEA_SHELL, [GAME_C]),
            (Venue.PEARL, [GAME_D]),
        )
        for venue, expected in venue_cases:
            with self.subTest(venue=venue):
                self.assertEqual(
                    self._query_ids(replace(HistoryFilterDraft.empty(), venue=venue)),
                    expected,
                )
        assistant_cases: tuple[tuple[AssistantRole, list[str]], ...] = (
            (AssistantRole.HANIYA, [GAME_B, GAME_A, GAME_E]),
            (AssistantRole.ADLER, [GAME_C, GAME_D]),
        )
        for assistant, expected in assistant_cases:
            with self.subTest(assistant=assistant):
                self.assertEqual(
                    self._query_ids(
                        replace(HistoryFilterDraft.empty(), assistant=assistant)
                    ),
                    expected,
                )

    def test_box_and_buff_filters(self) -> None:
        box_cases: tuple[tuple[BoxType, list[str]], ...] = (
            (BoxType.CORAL_MECHANICAL, [GAME_A, GAME_E]),
            (BoxType.CORAL_LEATHER, [GAME_B]),
            (BoxType.SHELL_SOAKED, [GAME_C]),
            (BoxType.PEARL_BRIGHT, [GAME_D]),
        )
        for box, expected in box_cases:
            with self.subTest(box=box):
                self.assertEqual(
                    self._query_ids(replace(HistoryFilterDraft.empty(), box=box)),
                    expected,
                )
        buff_cases: tuple[tuple[FieldBuff, list[str]], ...] = (
            (FieldBuff.GOLD_DOUBLE, [GAME_A, GAME_E]),
            (FieldBuff.PURPLE_DOUBLE, [GAME_B]),
            (FieldBuff.STANDARD, [GAME_C]),
            (FieldBuff.DARK, [GAME_D]),
        )
        for buff, expected in buff_cases:
            with self.subTest(buff=buff):
                self.assertEqual(
                    self._query_ids(replace(HistoryFilterDraft.empty(), buff=buff)),
                    expected,
                )

    def test_model_filters(self) -> None:
        cases: tuple[tuple[HistoryFilterDraft, list[str]], ...] = (
            (replace(HistoryFilterDraft.empty(), valuation_model_id="single_cell_average"), [GAME_B, GAME_A, GAME_E, GAME_D]),
            (replace(HistoryFilterDraft.empty(), valuation_model_id="valuation_beta"), [GAME_C]),
            (replace(HistoryFilterDraft.empty(), valuation_config="standard"), [GAME_A, GAME_E]),
            (replace(HistoryFilterDraft.empty(), valuation_config="aggressive"), [GAME_B]),
            (replace(HistoryFilterDraft.empty(), valuation_config="conservative"), [GAME_D]),
            (replace(HistoryFilterDraft.empty(), valuation_config="config_beta"), [GAME_C]),
            (replace(HistoryFilterDraft.empty(), bidding_model_id="simple_linear"), [GAME_B, GAME_A, GAME_E, GAME_D]),
            (replace(HistoryFilterDraft.empty(), bidding_model_id="bidding_beta"), [GAME_C]),
            (replace(HistoryFilterDraft.empty(), valuation_model_id="no_such_model"), []),
        )
        for draft, expected in cases:
            with self.subTest(draft=draft):
                self.assertEqual(self._query_ids(draft), expected)

    def test_combined_filters(self) -> None:
        cases: tuple[tuple[HistoryFilterDraft, list[str]], ...] = (
            (
                replace(
                    HistoryFilterDraft.empty(),
                    venue=Venue.CORAL,
                    outcome=HistoryOutcome.OTHER_WON,
                ),
                [GAME_A],
            ),
            (
                replace(
                    HistoryFilterDraft.empty(),
                    assistant=AssistantRole.ADLER,
                    outcome=HistoryOutcome.OTHER_WON,
                ),
                [GAME_D],
            ),
            (
                replace(
                    HistoryFilterDraft.empty(),
                    venue=Venue.CORAL,
                    buff=FieldBuff.GOLD_DOUBLE,
                    outcome=HistoryOutcome.EXITED,
                ),
                [GAME_E],
            ),
            (
                replace(
                    HistoryFilterDraft.empty(),
                    assistant=AssistantRole.ADLER,
                    box=BoxType.PEARL_BRIGHT,
                ),
                [GAME_D],
            ),
            (
                replace(
                    HistoryFilterDraft.empty(),
                    valuation_model_id="single_cell_average",
                    valuation_config="standard",
                ),
                [GAME_A, GAME_E],
            ),
            (
                replace(
                    HistoryFilterDraft.empty(),
                    valuation_config="aggressive",
                ),
                [GAME_B],
            ),
            (
                replace(
                    HistoryFilterDraft.empty(),
                    venue=Venue.CORAL,
                    outcome=HistoryOutcome.SELF_WON,
                    buff=FieldBuff.PURPLE_DOUBLE,
                ),
                [GAME_B],
            ),
            (
                replace(
                    HistoryFilterDraft.empty(),
                    box=BoxType.CORAL_MECHANICAL,
                    outcome=HistoryOutcome.OTHER_WON,
                    venue=Venue.CORAL,
                ),
                [GAME_A],
            ),
        )
        for draft, expected in cases:
            with self.subTest(draft=draft):
                self.assertEqual(self._query_ids(draft), expected)

    # ---- 本地日期筛选（跨日/单边/起止同日）

    def test_finished_local_day_envelopes_cross_utc_boundary(self) -> None:
        day20: HistoryFilterDraft = replace(
            HistoryFilterDraft.empty(),
            finished_from=date(2026, 12, 20),
            finished_to=date(2026, 12, 20),
        )
        self.assertEqual(self._query_ids(day20), [GAME_B, GAME_A, GAME_E])
        # 本地 12-20 包含 UTC 12-19 16:30 的 E，却不包含 UTC 12-20 16:10 的 C。
        self.assertIn(GAME_E, self._query_ids(day20))
        self.assertNotIn(GAME_C, self._query_ids(day20))

        self.assertEqual(
            self._query_ids(
                replace(HistoryFilterDraft.empty(), finished_from=date(2026, 12, 20))
            ),
            [GAME_C, GAME_B, GAME_A, GAME_E],
        )
        self.assertEqual(
            self._query_ids(
                replace(HistoryFilterDraft.empty(), finished_to=date(2026, 12, 20))
            ),
            [GAME_B, GAME_A, GAME_E, GAME_D],
        )
        self.assertEqual(
            self._query_ids(
                replace(HistoryFilterDraft.empty(), finished_from=date(2026, 12, 21))
            ),
            [GAME_C],
        )
        self.assertEqual(
            self._query_ids(
                replace(HistoryFilterDraft.empty(), finished_to=date(2026, 12, 19))
            ),
            [GAME_D],
        )

    def test_started_date_filters_use_started_at(self) -> None:
        self.assertEqual(
            self._query_ids(
                replace(HistoryFilterDraft.empty(), started_from=date(2026, 12, 20))
            ),
            [GAME_C, GAME_B, GAME_A],
        )
        self.assertEqual(
            self._query_ids(
                replace(HistoryFilterDraft.empty(), started_to=date(2026, 12, 20))
            ),
            [GAME_B, GAME_A, GAME_E, GAME_D],
        )
        day19: HistoryFilterDraft = replace(
            HistoryFilterDraft.empty(),
            started_from=date(2026, 12, 19),
            started_to=date(2026, 12, 19),
        )
        self.assertEqual(self._query_ids(day19), [GAME_E, GAME_D])
        day20: HistoryFilterDraft = replace(
            HistoryFilterDraft.empty(),
            started_from=date(2026, 12, 20),
            started_to=date(2026, 12, 20),
        )
        self.assertEqual(self._query_ids(day20), [GAME_B, GAME_A])
        self.assertEqual(
            self._query_ids(
                replace(HistoryFilterDraft.empty(), started_from=date(2026, 12, 21))
            ),
            [GAME_C],
        )

    def test_local_tz_changes_day_membership(self) -> None:
        utc_service: HistoryService = HistoryService(
            self.store, self.catalog, local_tz=timezone.utc
        )
        draft: HistoryFilterDraft = replace(
            HistoryFilterDraft.empty(),
            finished_from=date(2026, 12, 20),
            finished_to=date(2026, 12, 20),
        )
        self.assertEqual(self._query_ids(draft, service=utc_service), [GAME_C, GAME_B, GAME_A])
        self.assertEqual(self._query_ids(draft), [GAME_B, GAME_A, GAME_E])
        # 显式 local_tz 覆盖服务默认时区
        result: HistoryPageResult = self.service.query(
            draft, page_index=0, page_size=20, local_tz=timezone.utc
        )
        self.assertEqual(_page_ids(result.page), [GAME_C, GAME_B, GAME_A])

    def test_date_combinations_with_other_filters(self) -> None:
        draft: HistoryFilterDraft = replace(
            HistoryFilterDraft.empty(),
            finished_from=date(2026, 12, 20),
            finished_to=date(2026, 12, 20),
            outcome=HistoryOutcome.EXITED,
        )
        self.assertEqual(self._query_ids(draft), [GAME_E])
        started_draft: HistoryFilterDraft = replace(
            HistoryFilterDraft.empty(),
            started_from=date(2026, 12, 19),
            started_to=date(2026, 12, 19),
            venue=Venue.CORAL,
        )
        self.assertEqual(self._query_ids(started_draft), [GAME_E])

    # ---- 金额/收益范围（闭区间、负收益、NULL/EXITED）

    def test_deal_price_boundaries_are_inclusive(self) -> None:
        cases: tuple[tuple[HistoryFilterDraft, list[str]], ...] = (
            (
                replace(
                    HistoryFilterDraft.empty(),
                    deal_price_min=IntDraft.of(1_000_000),
                    deal_price_max=IntDraft.of(1_500_000),
                ),
                [GAME_A, GAME_D],
            ),
            (
                replace(HistoryFilterDraft.empty(), deal_price_min=IntDraft.of(1_500_000)),
                [GAME_B, GAME_D],
            ),
            (
                replace(HistoryFilterDraft.empty(), deal_price_max=IntDraft.of(1_000_000)),
                [GAME_C, GAME_A],
            ),
            (
                replace(HistoryFilterDraft.empty(), deal_price_min=IntDraft.of(0)),
                [GAME_C, GAME_B, GAME_A, GAME_D],
            ),
            (
                replace(HistoryFilterDraft.empty(), deal_price_min=IntDraft.of(2_000_000)),
                [GAME_B],
            ),
            (
                replace(HistoryFilterDraft.empty(), deal_price_min=IntDraft.of(3_000_000)),
                [GAME_B],
            ),
            (
                replace(HistoryFilterDraft.empty(), deal_price_min=IntDraft.of(3_000_001)),
                [],
            ),
        )
        for draft, expected in cases:
            with self.subTest(draft=draft):
                self.assertEqual(self._query_ids(draft), expected)

    def test_actual_value_boundaries(self) -> None:
        cases: tuple[tuple[HistoryFilterDraft, list[str]], ...] = (
            (
                replace(
                    HistoryFilterDraft.empty(),
                    actual_value_min=IntDraft.of(900_000),
                    actual_value_max=IntDraft.of(1_080_000),
                ),
                [GAME_C, GAME_A],
            ),
            (
                replace(HistoryFilterDraft.empty(), actual_value_min=IntDraft.of(1_080_000)),
                [GAME_B, GAME_A, GAME_D],
            ),
            (
                replace(HistoryFilterDraft.empty(), actual_value_max=IntDraft.of(900_000)),
                [GAME_C],
            ),
            (
                replace(HistoryFilterDraft.empty(), actual_value_min=IntDraft.of(900_000)),
                [GAME_C, GAME_B, GAME_A, GAME_D],
            ),
        )
        for draft, expected in cases:
            with self.subTest(draft=draft):
                self.assertEqual(self._query_ids(draft), expected)

    def test_profit_loss_includes_zero_and_negative(self) -> None:
        cases: tuple[tuple[HistoryFilterDraft, list[str]], ...] = (
            (
                replace(
                    HistoryFilterDraft.empty(),
                    profit_loss_min=IntDraft.of(-200_000),
                    profit_loss_max=IntDraft.of(-150_000),
                ),
                [GAME_B, GAME_D],
            ),
            (
                replace(
                    HistoryFilterDraft.empty(),
                    profit_loss_min=IntDraft.of(-200_000),
                    profit_loss_max=IntDraft.of(-200_000),
                ),
                [GAME_B],
            ),
            (
                replace(HistoryFilterDraft.empty(), profit_loss_min=IntDraft.of(0)),
                [GAME_C, GAME_A],
            ),
            (
                replace(HistoryFilterDraft.empty(), profit_loss_max=IntDraft.of(0)),
                [GAME_C, GAME_B, GAME_D],
            ),
            (
                replace(HistoryFilterDraft.empty(), profit_loss_min=IntDraft.of(80_000)),
                [GAME_A],
            ),
            (
                replace(HistoryFilterDraft.empty(), profit_loss_min=IntDraft.of(999_999_999)),
                [],
            ),
        )
        for draft, expected in cases:
            with self.subTest(draft=draft):
                self.assertEqual(self._query_ids(draft), expected)

    def test_amount_range_excludes_null_exited_rows(self) -> None:
        self.assertEqual(
            self._query_ids(
                replace(HistoryFilterDraft.empty(), profit_loss_min=IntDraft.of(0))
            ),
            [GAME_C, GAME_A],
        )
        self.assertEqual(
            self._query_ids(
                replace(
                    HistoryFilterDraft.empty(),
                    outcome=HistoryOutcome.EXITED,
                    deal_price_min=IntDraft.of(0),
                )
            ),
            [],
        )
        self.assertEqual(
            self._query_ids(
                replace(
                    HistoryFilterDraft.empty(),
                    venue=Venue.CORAL,
                    profit_loss_max=IntDraft.of(0),
                )
            ),
            [GAME_B],
        )
        combined: HistoryFilterDraft = replace(
            HistoryFilterDraft.empty(),
            outcome=HistoryOutcome.OTHER_WON,
            profit_loss_min=IntDraft.of(0),
        )
        self.assertEqual(self._query_ids(combined), [GAME_A])
        no_results: HistoryPageResult = self.service.query(
            replace(HistoryFilterDraft.empty(), profit_loss_min=IntDraft.of(999_999_999)),
            page_index=0,
            page_size=20,
        )
        self.assertEqual(no_results.page.total, 0)
        self.assertEqual(no_results.page.items, ())
        self.assertEqual(no_results.occurrences, ())

    # ---- 藏品统计与详情

    def test_occurrences_respect_same_filter(self) -> None:
        cases: tuple[tuple[GameFilter, list[tuple[int, int, int]]], ...] = (
            (GameFilter(outcome=HistoryOutcome.OTHER_WON), [(11, 2, 2), (21, 2, 2), (31, 2, 2)]),
            (GameFilter(venue=Venue.CORAL), [(11, 2, 2), (21, 2, 2), (31, 2, 2)]),
            (GameFilter(deal_price=IntRange.at_least(1_500_000)), [(11, 2, 2), (21, 2, 2), (31, 2, 2)]),
            (GameFilter(outcome=HistoryOutcome.EXITED), []),
            (GameFilter(assistant=AssistantRole.ADLER), [(11, 2, 2), (21, 2, 2), (31, 2, 2), (999, 1, 1)]),
            (GameFilter(valuation_config="standard"), [(11, 1, 1), (21, 1, 1), (31, 1, 1)]),
            (GameFilter(valuation_config="standard", outcome=HistoryOutcome.EXITED), []),
        )
        for query, expected in cases:
            with self.subTest(query=query):
                self.assertEqual(
                    _occurrence_rows(self.service.item_occurrences(query)), expected
                )

    def test_get_game_round_trip_and_missing(self) -> None:
        record_a: GameRecord | None = self.service.get_game(GAME_A)
        self.assertIsNotNone(record_a)
        if record_a is not None:
            self.assertEqual(record_a, expected_canonical(self.records[0]))
        record_e: GameRecord | None = self.service.get_game(GAME_E)
        self.assertIsNotNone(record_e)
        if record_e is not None:
            self.assertEqual(record_e, expected_canonical(self.records[4]))
            self.assertIsNone(record_e.settlement)
            self.assertEqual(record_e.final_grid, ())
        self.assertIsNone(self.service.get_game("game-not-exist"))
        with self.assertRaises(ValueError):
            self.service.get_game("")

    def test_errors_are_not_swallowed(self) -> None:
        faulty_list: HistoryService = HistoryService(
            _FaultyReader(self.store, fail_list=True), self.catalog, local_tz=LOCAL_TZ
        )
        with self.assertRaises(StorageDataError) as list_context:
            faulty_list.query_page(GameFilter(), page_index=0, page_size=20)
        self.assertIn("模拟列表坏数据", str(list_context.exception))

        faulty_occurrences: HistoryService = HistoryService(
            _FaultyReader(self.store, fail_occurrences=True),
            self.catalog,
            local_tz=LOCAL_TZ,
        )
        page: GamePage = faulty_occurrences.list_page(
            GameFilter(), page_index=0, page_size=20
        )
        self.assertEqual(page.total, 5)
        with self.assertRaises(StorageDataError):
            faulty_occurrences.item_occurrences(GameFilter())
        with self.assertRaises(StorageDataError):
            faulty_occurrences.query_page(GameFilter(), page_index=0, page_size=20)

        faulty_detail: HistoryService = HistoryService(
            _FaultyReader(self.store, fail_detail=True), self.catalog, local_tz=LOCAL_TZ
        )
        with self.assertRaises(StorageDataError):
            faulty_detail.get_game(GAME_A)
        self.assertEqual(
            faulty_detail.list_page(GameFilter(), page_index=0, page_size=20).total, 5
        )

    def test_validation_errors_happen_before_store_access(self) -> None:
        recording: _RecordingReader = _RecordingReader(self.store)
        service: HistoryService = HistoryService(
            recording, self.catalog, local_tz=LOCAL_TZ
        )
        with self.assertRaises(HistoryFilterError):
            service.query(
                replace(
                    HistoryFilterDraft.empty(),
                    finished_from=date(2026, 12, 21),
                    finished_to=date(2026, 12, 20),
                ),
                page_index=0,
                page_size=20,
            )
        with self.assertRaises(HistoryFilterError):
            service.query(
                replace(
                    HistoryFilterDraft.empty(),
                    profit_loss_min=IntDraft.of(100),
                    profit_loss_max=IntDraft.of(-100),
                ),
                page_index=0,
                page_size=20,
            )
        self.assertEqual(recording.list_calls, [])
        self.assertEqual(recording.occurrence_calls, [])
        # 直接查询也不吞错误
        with self.assertRaises(StorageDataError):
            HistoryService(
                _FaultyReader(self.store, fail_list=True), self.catalog, local_tz=LOCAL_TZ
            ).query(
                HistoryFilterDraft.empty(), page_index=0, page_size=20
            )


class TestHistoryServicePaginationDataset(unittest.TestCase):
    """用于 UI 分页的 25 局数据集在应用层的一致性（顺序/总数）。"""

    def test_twenty_five_games_order_and_filter(self) -> None:
        temporary: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        store: SqliteGameStore = SqliteGameStore(Path(temporary.name) / "paging.sqlite3")
        self.addCleanup(store.close)
        records: tuple[GameRecord, ...] = build_pagination_dataset()
        self.assertEqual(len(records), 25)
        save_records(store, records)
        service: HistoryService = HistoryService(
            store, JsonCatalog.load_default(), local_tz=LOCAL_TZ
        )
        first: HistoryPageResult = service.query_page(
            GameFilter(), page_index=0, page_size=20
        )
        self.assertEqual(first.page.total, 25)
        self.assertEqual(len(first.page.items), 20)
        self.assertEqual(first.page.items[0].game_id, "page-coral-03")
        self.assertEqual(first.page.items[2].game_id, "page-coral-01")
        self.assertEqual(first.page.items[3].game_id, "page-shell-22")
        second: HistoryPageResult = service.query_page(
            GameFilter(), page_index=1, page_size=20
        )
        self.assertEqual(
            [item.game_id for item in second.page.items],
            [
                "page-shell-05",
                "page-shell-04",
                "page-shell-03",
                "page-shell-02",
                "page-shell-01",
            ],
        )
        self.assertEqual(second.page.offset, 20)
        self.assertEqual(second.page.total, 25)
        coral: HistoryPageResult = service.query(
            replace(HistoryFilterDraft.empty(), venue=Venue.CORAL),
            page_index=0,
            page_size=20,
        )
        self.assertEqual(coral.page.total, 3)
        self.assertEqual(
            [item.game_id for item in coral.page.items],
            ["page-coral-03", "page-coral-02", "page-coral-01"],
        )
        self.assertEqual(
            _occurrence_rows(coral.occurrences), [(1, 3, 3), (31, 3, 3)]
        )


if __name__ == "__main__":
    unittest.main()
