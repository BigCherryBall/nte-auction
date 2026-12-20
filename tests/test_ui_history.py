"""P6 对局数据页测试：展示层格式化/用户摘要详情 HTML 与离屏 PySide6 页面交互。

- 顶层先设置 ``QT_QPA_PLATFORM=offscreen`` 再导入 PySide6；不需要显示器；
- QApplication 全模块单例复用；每个测试结束关闭并 ``deleteLater`` 页面；
- UI 测试全部使用临时 SQLite（真实 ``SqliteGameStore`` + 真实 ``GameRecord``），
  不触碰 ``data/`` 真实历史库，不需要游戏窗口；
- 错误态用定向故障替身或真实坏库验证，不依赖模态弹窗。
"""

from __future__ import annotations

import os

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import html as html_lib
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDateEdit,
    QFrame,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QWidget,
)

from nte_auction.app.history import (
    FilterOption,
    HistoryFilterOptions,
    HistoryReader,
    HistoryService,
)
from nte_auction.domain.config import RunConfig
from nte_auction.domain.enums import BoxType, GameResult, Venue
from nte_auction.domain.observations import SettlementObservation
from nte_auction.domain.records import GameRecord
from nte_auction.models.bidding import AssistantRole
from nte_auction.models.catalog import CatalogItem, JsonCatalog
from nte_auction.models.contracts import FieldBuff
from nte_auction.storage import (
    GameFilter,
    GamePage,
    GameSummary,
    HistoryOutcome,
    ItemOccurrence,
    SqliteGameStore,
    StorageDataError,
    StorageError,
)
from nte_auction.ui.history_page import (
    DETAIL_EMPTY_RESULT_TEXT,
    DETAIL_PLACEHOLDER_TEXT,
    EMPTY_RESULT_TEXT,
    NO_OCCURRENCES_TEXT,
    OCCURRENCES_UNAVAILABLE_TEXT,
    PAGE_SIZE_OPTIONS,
    SUMMARY_ERROR_TEXT,
    HistoryPage,
)
from nte_auction.ui.presenters import (
    EMPTY_AMOUNT,
    GAME_TABLE_HEADERS,
    MONEY_SYMBOL,
    OCCURRENCE_TABLE_HEADERS,
    format_local_datetime,
    format_local_datetime_with_offset,
    format_model_parameter_value,
    format_money,
    format_ratio_percent,
    format_signed_money,
    game_table_cells,
    occurrence_table_cells,
    outcome_label,
    parameter_kind_label,
    render_game_detail,
    render_notice,
    result_label,
    short_option_label,
)
from tests.history_ui_test_helpers import (
    GAME_A,
    GAME_B,
    GAME_C,
    GAME_D,
    GAME_E,
    LOCAL_TZ,
    MAIN_RESULT_ORDER,
    RUN_ID,
    build_main_dataset,
    build_pagination_dataset,
    ensure_qapp,
    make_no_provenance_record,
    make_test_options,
    save_records,
)
from tests.storage_test_helpers import (
    config_variant,
    make_exited_record,
    make_rich_config,
    make_round_one_exit_record,
    make_six_round_record,
    with_box_buff,
)

UTC = timezone.utc

# 展示层/页面断言用的关键 token
EXITED_NOTICE_TOKEN: str = "已退出，无结算与真值藏品"
_OLD_EXITED_TOKEN: str = "退出，无结算、无真值"
_OLD_PROVENANCE_TOKEN: str = "模型参数与版本未采集"


# ---------------------------------------------------------------------------
# Qt / 页面辅助
# ---------------------------------------------------------------------------


def _dispose_page(page: QWidget) -> None:
    """测试结束关闭并 deleteLater 页面，处理延迟删除事件。"""
    page.close()
    page.deleteLater()
    ensure_qapp().processEvents()


def _plain_text_from_html(html_text: str) -> str:
    """用 QTextBrowser 解析详情 HTML，返回用户实际可读的纯文本。"""
    browser: QTextBrowser = QTextBrowser()
    browser.setHtml(html_text)
    plain: str = browser.toPlainText()
    browser.deleteLater()
    ensure_qapp().processEvents()
    return plain


def _model_labels_for(
    record: GameRecord, options: HistoryFilterOptions
) -> dict[str, str]:
    """按页面相同口径解析三组模型/配置显示名，用于直接调用详情渲染器。"""

    def pick(candidates: tuple[FilterOption, ...], value: str) -> str:
        for option in candidates:
            if option.value == value:
                return short_option_label(option.label)
        return value

    return {
        "valuation_model_label": pick(
            options.valuation_models, record.config.valuation_model_id
        ),
        "valuation_config_label": pick(
            options.valuation_configs, record.config.valuation_config
        ),
        "bidding_model_label": pick(
            options.bidding_models, record.config.bidding_model_id
        ),
    }


def _detail_plain_for(
    record: GameRecord,
    catalog: JsonCatalog,
    options: HistoryFilterOptions,
    **label_overrides: str,
) -> str:
    """用显示名渲染详情并返回 QTextBrowser 可读纯文本。"""
    labels: dict[str, str] = _model_labels_for(record, options)
    labels.update(label_overrides)
    return _plain_text_from_html(
        render_game_detail(record, catalog, local_tz=LOCAL_TZ, **labels)
    )


def _make_new_exit_record() -> GameRecord:
    """刷新测试用的新退出局（完成时间晚于主数据集全部对局）。"""
    config: RunConfig = config_variant(
        make_rich_config(), venue=Venue.CORAL, assistant=AssistantRole.HANIYA
    )
    record: GameRecord = make_exited_record(
        game_id="game-history-e2",
        run_id=RUN_ID,
        game_index=6,
        started_at=datetime(
            2026, 12, 23, 9, 55, 0, tzinfo=LOCAL_TZ
        ).astimezone(UTC),
        finished_at=datetime(
            2026, 12, 23, 10, 5, 0, tzinfo=LOCAL_TZ
        ).astimezone(UTC),
        config=config,
    )
    return with_box_buff(
        record, box=BoxType.CORAL_MECHANICAL, buff=FieldBuff.GOLD_DOUBLE
    )


class _DelegatingReader:
    """默认原样委托真实 store 的只读替身基类。"""

    _inner: HistoryReader

    def __init__(self, inner: HistoryReader) -> None:
        self._inner = inner

    def list_games(
        self, query: GameFilter | None, *, limit: int, offset: int
    ) -> GamePage:
        return self._inner.list_games(query, limit=limit, offset=offset)

    def get_game(self, game_id: str) -> GameRecord | None:
        return self._inner.get_game(game_id)

    def item_occurrences(
        self, query: GameFilter | None
    ) -> tuple[ItemOccurrence, ...]:
        return self._inner.item_occurrences(query)


class _MissingDetailReader(_DelegatingReader):
    """列表/统计正常，但详情读取返回 None（模拟记录已被清理）。"""

    def get_game(self, game_id: str) -> GameRecord | None:
        return None


class _FaultyDetailReader(_DelegatingReader):
    """列表/统计正常，但详情读取抛坏数据异常。"""

    def get_game(self, game_id: str) -> GameRecord | None:
        raise StorageDataError("模拟详情损坏")


class _FlakyListReader(_DelegatingReader):
    """可切换列表查询故障（其余读取正常），用于验证错误态与恢复。"""

    fail_list: bool

    def __init__(self, inner: HistoryReader) -> None:
        super().__init__(inner)
        self.fail_list = True

    def list_games(
        self, query: GameFilter | None, *, limit: int, offset: int
    ) -> GamePage:
        if self.fail_list:
            raise StorageError("模拟列表故障")
        return super().list_games(query, limit=limit, offset=offset)


class _FlakyOccurrencesReader(_DelegatingReader):
    """可切换藏品统计故障（列表/详情正常），用于验证统计错误单独显示。"""

    fail_occurrences: bool

    def __init__(self, inner: HistoryReader) -> None:
        super().__init__(inner)
        self.fail_occurrences = True

    def item_occurrences(
        self, query: GameFilter | None
    ) -> tuple[ItemOccurrence, ...]:
        if self.fail_occurrences:
            raise StorageDataError("模拟藏品统计故障")
        return super().item_occurrences(query)


class _PageTestBase(unittest.TestCase):
    """共享夹具：单例 QApplication、图鉴、选项与每测试独立的临时 SQLite。"""

    app: QApplication
    catalog: JsonCatalog
    options: HistoryFilterOptions
    store: SqliteGameStore
    records: tuple[GameRecord, ...]
    service: HistoryService
    database_path: Path

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = ensure_qapp()
        cls.catalog = JsonCatalog.load_default()
        cls.options = make_test_options()

    def setUp(self) -> None:
        temporary: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.database_path = Path(temporary.name) / "history.sqlite3"
        self.store = SqliteGameStore(self.database_path)
        self.addCleanup(self.store.close)
        self.records = build_main_dataset()
        save_records(self.store, self.records)
        self.service = HistoryService(self.store, self.catalog, local_tz=LOCAL_TZ)

    # ---- 存储/页面构造

    def _new_store(self, records: tuple[GameRecord, ...]) -> SqliteGameStore:
        temporary: tempfile.TemporaryDirectory[str] = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        store: SqliteGameStore = SqliteGameStore(Path(temporary.name) / "extra.sqlite3")
        self.addCleanup(store.close)
        save_records(store, records)
        return store

    def _page(
        self,
        *,
        service: HistoryService | None = None,
        options: HistoryFilterOptions | None = None,
    ) -> HistoryPage:
        page: HistoryPage = HistoryPage(
            self.service if service is None else service,
            self.options if options is None else options,
        )
        page.resize(1100, 760)
        page.show()
        self.app.processEvents()
        self.addCleanup(_dispose_page, page)
        return page

    def _stored(self, game_id: str) -> GameRecord:
        record: GameRecord | None = self.service.get_game(game_id)
        if record is None:
            raise AssertionError(f"夹具缺少记录：{game_id}")
        return record

    # ---- 控件查找

    def _label(self, page: HistoryPage, name: str) -> QLabel:
        widget: QLabel | None = page.findChild(QLabel, name)
        if widget is None:
            raise AssertionError(f"缺少 QLabel：{name}")
        return widget

    def _combo(self, page: HistoryPage, name: str) -> QComboBox:
        widget: QComboBox | None = page.findChild(QComboBox, name)
        if widget is None:
            raise AssertionError(f"缺少 QComboBox：{name}")
        return widget

    def _line_edit(self, page: HistoryPage, name: str) -> QLineEdit:
        widget: QLineEdit | None = page.findChild(QLineEdit, name)
        if widget is None:
            raise AssertionError(f"缺少 QLineEdit：{name}")
        return widget

    def _date_edit(self, page: HistoryPage, name: str) -> QDateEdit:
        widget: QDateEdit | None = page.findChild(QDateEdit, name)
        if widget is None:
            raise AssertionError(f"缺少 QDateEdit：{name}")
        return widget

    def _button(self, page: HistoryPage, name: str) -> QPushButton:
        widget: QPushButton | None = page.findChild(QPushButton, name)
        if widget is None:
            raise AssertionError(f"缺少 QPushButton：{name}")
        return widget

    def _table(self, page: HistoryPage, name: str = "table") -> QTableWidget:
        widget: QTableWidget | None = page.findChild(QTableWidget, name)
        if widget is None:
            raise AssertionError(f"缺少 QTableWidget：{name}")
        return widget

    def _browser(self, page: HistoryPage) -> QTextBrowser:
        widget: QTextBrowser | None = page.findChild(QTextBrowser, "detail_browser")
        if widget is None:
            raise AssertionError("缺少 detail_browser")
        return widget

    # ---- 交互与读取

    def _click(self, page: HistoryPage, name: str) -> None:
        self._button(page, name).click()
        self.app.processEvents()

    def _query(self, page: HistoryPage) -> None:
        self._click(page, "query_button")

    def _select_combo(self, page: HistoryPage, name: str, text: str) -> None:
        combo: QComboBox = self._combo(page, name)
        index: int = combo.findText(text)
        if index < 0:
            items: list[str] = [combo.itemText(i) for i in range(combo.count())]
            raise AssertionError(f"{name} 找不到选项“{text}”，现有：{items}")
        combo.setCurrentIndex(index)
        self.app.processEvents()

    def _set_date(self, page: HistoryPage, name: str, day: date) -> None:
        edit: QDateEdit = self._date_edit(page, name)
        edit.setDate(QDate(day.year, day.month, day.day))
        self.app.processEvents()

    def _clear_date(self, page: HistoryPage, name: str) -> None:
        edit: QDateEdit = self._date_edit(page, name)
        edit.setDate(edit.minimumDate())
        self.app.processEvents()

    def _row_ids(self, table: QTableWidget) -> list[str]:
        ids: list[str] = []
        for row in range(table.rowCount()):
            item: QTableWidgetItem | None = table.item(row, 0)
            if item is None:
                raise AssertionError(f"表格第 {row} 行缺少第 0 列")
            raw: str | None = item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(raw, str) or not raw:
                raise AssertionError(f"表格第 {row} 行缺少 game_id（UserRole）")
            ids.append(raw)
        return ids

    def _row_for_game(self, table: QTableWidget, game_id: str) -> int:
        ids: list[str] = self._row_ids(table)
        if game_id not in ids:
            raise AssertionError(f"表格中没有 {game_id}：{ids}")
        return ids.index(game_id)

    def _row_cells(self, table: QTableWidget, row: int) -> list[str]:
        cells: list[str] = []
        for column in range(table.columnCount()):
            item: QTableWidgetItem | None = table.item(row, column)
            cells.append("" if item is None else item.text())
        return cells

    def _game_row_cells(self, page: HistoryPage, game_id: str) -> list[str]:
        table: QTableWidget = self._table(page)
        return self._row_cells(table, self._row_for_game(table, game_id))

    def _select_game(self, page: HistoryPage, game_id: str) -> None:
        table: QTableWidget = self._table(page)
        table.selectRow(self._row_for_game(table, game_id))
        self.app.processEvents()

    def _detail_plain(self, page: HistoryPage) -> str:
        return self._browser(page).toPlainText()

    def _error_text(self, page: HistoryPage) -> str:
        return self._label(page, "error_label").text()

    def _summary_text(self, page: HistoryPage) -> str:
        return self._label(page, "summary_label").text()

    def _page_text(self, page: HistoryPage) -> str:
        return self._label(page, "page_label").text()

    def _occurrence_rows(self, page: HistoryPage) -> list[list[str]]:
        table: QTableWidget = self._table(page, "occurrences_table")
        rows: list[list[str]] = []
        for row in range(table.rowCount()):
            rows.append(self._row_cells(table, row))
        return rows


# ---------------------------------------------------------------------------
# 展示层（不依赖页面，仅用 QTextBrowser 解析 HTML）
# ---------------------------------------------------------------------------


class TestPresenters(_PageTestBase):
    """中文格式化、列表单元格与用户摘要详情 HTML。"""

    def test_money_signed_percent_and_enum_labels(self) -> None:
        self.assertEqual(MONEY_SYMBOL, "¥")
        self.assertEqual(EMPTY_AMOUNT, "—")
        self.assertEqual(format_money(0), "¥0")
        self.assertEqual(format_money(1_234_567), "¥1,234,567")
        self.assertEqual(format_money(-1_000), "-¥1,000")
        self.assertEqual(format_signed_money(80_000), "+¥80,000")
        self.assertEqual(format_signed_money(-200_000), "-¥200,000")
        self.assertEqual(format_signed_money(0), "¥0")
        self.assertEqual(format_signed_money(1), "+¥1")
        self.assertEqual(format_ratio_percent(0.125), "+12.5%")
        self.assertEqual(format_ratio_percent(0.0), "0%")
        self.assertEqual(format_ratio_percent(-0.5), "-50%")
        self.assertEqual(format_ratio_percent(1.0), "+100%")
        self.assertEqual(format_ratio_percent(0.05), "+5%")

        self.assertEqual(outcome_label(HistoryOutcome.SELF_WON), "我方获胜")
        self.assertEqual(outcome_label(HistoryOutcome.OTHER_WON), "他人获胜")
        self.assertEqual(outcome_label(HistoryOutcome.NO_SALE), "流拍")
        self.assertEqual(outcome_label(HistoryOutcome.EXITED), "退出")
        self.assertEqual(result_label(GameResult.SELF_WON), "我方获胜")
        self.assertEqual(result_label(GameResult.OTHER_WON), "他人获胜")
        self.assertEqual(result_label(GameResult.NO_SALE), "流拍")
        self.assertEqual(result_label(None), "退出（无结算）")

    def test_short_option_label(self) -> None:
        self.assertEqual(short_option_label("单格均价（single_cell_average）"), "单格均价")
        self.assertEqual(short_option_label("标准型（standard）"), "标准型")
        self.assertEqual(short_option_label("单格均价"), "单格均价")
        self.assertEqual(short_option_label("simple_linear"), "simple_linear")
        self.assertEqual(short_option_label("简单线性 (simple_linear)"), "简单线性")
        self.assertEqual(short_option_label("（仅有括号）"), "（仅有括号）")
        self.assertEqual(short_option_label(""), "")

    def test_local_datetime_formatting_with_offset(self) -> None:
        moment: datetime = datetime(2026, 12, 20, 4, 5, 30, 123456, tzinfo=UTC)
        self.assertEqual(format_local_datetime(moment, LOCAL_TZ), "2026-12-20 12:05:30")
        self.assertEqual(
            format_local_datetime_with_offset(moment, LOCAL_TZ),
            "2026-12-20 12:05:30（UTC+08:00）",
        )
        self.assertEqual(
            format_local_datetime_with_offset(moment, timezone.utc),
            "2026-12-20 04:05:30（UTC+00:00）",
        )
        half_hour_west: timezone = timezone(timedelta(hours=-5, minutes=-30))
        self.assertEqual(
            format_local_datetime_with_offset(moment, half_hour_west),
            "2026-12-19 22:35:30（UTC-05:30）",
        )
        with self.assertRaises(ValueError):
            format_local_datetime(datetime(2026, 12, 20, 4, 5, 30), LOCAL_TZ)

    def test_model_parameter_value_and_kind_formatting(self) -> None:
        from nte_auction.models.snapshot import ModelParameter

        self.assertEqual(parameter_kind_label(ModelParameter.from_int("a", 1).kind), "整数（int）")
        cases: tuple[tuple[ModelParameter, str], ...] = (
            (ModelParameter.from_int("n", -5), "-5"),
            (ModelParameter.from_float("f", 0.35), "0.35"),
            (ModelParameter.from_float("g", 1.0), "1.0"),
            (ModelParameter.from_bool("b", True), "true"),
            (ModelParameter.from_bool("b", False), "false"),
            (ModelParameter.from_string("s", "文本"), "文本"),
            (ModelParameter.from_string("empty", ""), "（空字符串）"),
            (ModelParameter.from_int_tuple("it", (1, 2, 3)), "(1, 2, 3)"),
            (ModelParameter.from_int_tuple("it0", ()), "()"),
            (ModelParameter.from_float_tuple("ft", (0.2, 0.3)), "(0.2, 0.3)"),
            (ModelParameter.from_float_tuple("ft0", ()), "()"),
        )
        for parameter, expected in cases:
            with self.subTest(name=parameter.name, kind=parameter.kind):
                self.assertEqual(format_model_parameter_value(parameter), expected)
        self.assertEqual(
            parameter_kind_label(ModelParameter.from_float_tuple("ft", ()).kind),
            "浮点元组（float_tuple）",
        )

    def test_game_table_cells(self) -> None:
        page: GamePage = self.service.list_page(GameFilter(), page_index=0, page_size=20)
        summaries: dict[str, GameSummary] = {
            summary.game_id: summary for summary in page.items
        }
        cells_c: tuple[str, ...] = game_table_cells(
            summaries[GAME_C],
            local_tz=LOCAL_TZ,
            valuation_model_label="测试估价模型 Beta",
            valuation_config_label="Beta 配置",
            bidding_model_label="测试出价模型 Beta",
        )
        self.assertEqual(len(cells_c), len(GAME_TABLE_HEADERS))
        self.assertEqual(
            list(cells_c),
            [
                "2026-12-21 00:10:00",
                "海贝场",
                "阿德勒",
                "流拍",
                "¥0",
                "¥900,000",
                "¥0",
                "2",
                "测试估价模型 Beta / Beta 配置",
                "测试出价模型 Beta",
            ],
        )
        cells_e: tuple[str, ...] = game_table_cells(summaries[GAME_E], local_tz=LOCAL_TZ)
        self.assertEqual(cells_e[3], "退出")
        self.assertEqual(cells_e[4], EMPTY_AMOUNT)
        self.assertEqual(cells_e[5], EMPTY_AMOUNT)
        self.assertEqual(cells_e[6], EMPTY_AMOUNT)
        self.assertEqual(cells_e[0], "2026-12-20 00:30:00")
        # 未给标签时回退存储的稳定 ID
        self.assertEqual(cells_e[8], "single_cell_average / standard")
        self.assertEqual(cells_e[9], "simple_linear")
        cells_b: tuple[str, ...] = game_table_cells(summaries[GAME_B], local_tz=LOCAL_TZ)
        self.assertEqual(cells_b[6], "-¥200,000")
        self.assertEqual(cells_b[3], "我方获胜")
        self.assertEqual(GAME_TABLE_HEADERS[4:7], ("成交价", "实际价值", "收益"))

    def test_occurrence_table_cells(self) -> None:
        occurrence: ItemOccurrence = ItemOccurrence(
            item_id=11, occurrence_count=4, game_count=3
        )
        self.assertEqual(
            occurrence_table_cells(occurrence, item_name="未知门禁卡"),
            ("未知门禁卡", "4", "3"),
        )
        self.assertEqual(
            occurrence_table_cells(occurrence), ("#11 未知藏品", "4", "3")
        )
        self.assertEqual(OCCURRENCE_TABLE_HEADERS, ("藏品", "件数", "对局数"))

    def test_settled_detail_summary_and_settings(self) -> None:
        record: GameRecord = self._stored(GAME_A)
        plain: str = _detail_plain_for(record, self.catalog, self.options)
        for token in (
            "对局详情",
            "对局摘要",
            "结果",
            "他人获胜",
            "开始时间",
            "2026-12-20 11:55",
            "完成时间",
            "2026-12-20 12:05",
            "购买方",
            "老周",
            "成交价",
            "¥1,000,000",
            "实际价值",
            "¥1,080,000",
            "收益",
            "+¥80,000",
            "奖励金",
            "¥12,345",
            "对局设置",
            "场地",
            "珊瑚场",
            "角色",
            "哈尼娅",
            "仪器组",
            "高级泛用仪器组",
            "估价模型",
            "单格均价",
            "估价配置",
            "标准",
            "出价模型",
            "简单线性",
        ):
            self.assertIn(token, plain)
        # 只保留简短本地时间；不显示主键、原始枚举、口径注脚或“胜者”等旧字段名。
        for token in (
            GAME_A,
            RUN_ID,
            "UTC",
            "（本地）",
            "2026-12-20 11:55:30",
            "2026-12-20 12:05:30",
            "胜者",
            "winner_name",
            "结束类型",
            "局序号",
            "game_id",
            "run_id",
        ):
            self.assertNotIn(token, plain)

    def test_detail_two_argument_call_remains_compatible(self) -> None:
        """旧调用方式 render_game_detail(record, catalog, local_tz=...) 仍可直接使用。"""
        record: GameRecord = self._stored(GAME_A)
        plain: str = _plain_text_from_html(
            render_game_detail(record, self.catalog, local_tz=LOCAL_TZ)
        )
        for token in (
            "对局详情",
            "对局摘要",
            "购买方",
            "老周",
            "¥1,000,000",
            "关键回合",
            "真值藏品（3 件）",
        ):
            self.assertIn(token, plain)

    def test_settled_detail_key_rounds_and_truth_items(self) -> None:
        record: GameRecord = self._stored(GAME_A)
        plain: str = _detail_plain_for(record, self.catalog, self.options)
        for token in (
            "关键回合",
            "回合",
            "结果/操作",
            "系统估价",
            "模型建议",
            "最终出价",
            "使用道具",
        ):
            self.assertIn(token, plain)
        r1_row: str = (
            "R1\n出价\n¥120,000\n¥1,200,000\n¥1,000,000\n二格均价仪器"
        )
        r2_row: str = "R2\n出价\n¥150,000\n¥400,000\n¥400,000\n大型鉴定仪器"
        self.assertIn(r1_row, plain)
        self.assertIn(r2_row, plain)
        self.assertLess(plain.index(r1_row), plain.index(r2_row))

        # 最终真值只列名称、价值、品质；按结算真值顺序（存储后排序：31、21、11）。
        for token in (
            "真值藏品（3 件）",
            "藏品名称",
            "价值",
            "品质",
            "K01模型",
            "家用游戏机",
            "未知门禁卡",
            "¥1,080,000",
            "¥90,000",
            "未知",
            "红色",
            "白色",
            "绿色",
        ):
            self.assertIn(token, plain)
        self.assertLess(plain.index("K01模型"), plain.index("家用游戏机"))
        self.assertLess(plain.index("家用游戏机"), plain.index("未知门禁卡"))

        # 不再转储过程网格、回合四件套、动作回执、估价分布或旧口径说明。
        for token in (
            "累计网格",
            "最终真值网格",
            "settlement.final_grid",
            "轮廓",
            "坐标",
            "序号",
            "道具决策",
            "条件评估",
            "举报检查",
            "出价动作",
            "退出动作",
            "p10",
            "p90",
            "模型建议 ¥1,200,000 →",
            "来自结算页真值",
            "不是末回合累计网格",
        ):
            self.assertNotIn(token, plain)

    def test_exited_detail_has_no_fake_settlement_or_truth(self) -> None:
        record: GameRecord = self._stored(GAME_E)
        plain: str = _detail_plain_for(record, self.catalog, self.options)
        self.assertEqual(plain.count(EXITED_NOTICE_TOKEN), 1)
        for token in (
            "对局详情",
            "结果\n退出",
            "开始时间",
            "2026-12-19 23:50",
            "完成时间",
            "2026-12-20 00:30",
            EXITED_NOTICE_TOKEN,
            "对局设置",
            "估价模型",
            "单格均价",
            "估价配置",
            "标准",
            "出价模型",
            "简单线性",
            "关键回合",
            "R1\n出价\n¥120,000\n¥1,200,000\n¥1,000,000\n二格均价仪器",
            "R2\n退出 · 模型建议退出\n¥150,000\n¥50,000（建议退出）\n—\n—",
        ):
            self.assertIn(token, plain)
        for forbidden in (
            "购买方",
            "成交价",
            "实际价值",
            "收益",
            "奖励金",
            "藏品名称",
            "品质",
            "真值藏品（",
            "K01模型",
            "未知门禁卡",
            "¥0",
            "+¥",
            "-¥",
            _OLD_EXITED_TOKEN,
            "最终真值网格",
            "退出局无真值网格",
            "g2-r2-confirm-exit",
            "exit_actions",
            "final_bid_plan",
            "本回合以退出结束",
        ):
            self.assertNotIn(forbidden, plain)

    def test_minimal_round_one_exit_detail(self) -> None:
        record: GameRecord = make_round_one_exit_record()
        plain: str = _detail_plain_for(record, self.catalog, self.options)
        self.assertEqual(plain.count(EXITED_NOTICE_TOKEN), 1)
        for token in (
            "对局详情",
            "结果\n退出",
            "开始时间",
            "完成时间",
            EXITED_NOTICE_TOKEN,
            "对局设置",
            "场地",
            "珊瑚场",
            "估价模型",
            "单格均价",
            "估价配置",
            "标准",
            "出价模型",
            "简单线性",
            "关键回合",
            "R1\n退出 · 模型建议退出\n¥120,000\n建议退出\n—\n—",
        ):
            self.assertIn(token, plain)
        for forbidden in (
            "购买方",
            "成交价",
            "实际价值",
            "收益",
            "奖励金",
            "藏品名称",
            "品质",
            "真值藏品（",
            "¥0",
            "无出价决策记录",
            "无最终出价计划",
            "无道具动作记录",
            "无估价记录",
            "无举报检查记录",
            "无条件评估记录",
            "g-r1-exit-open",
            "g-r1-exit-confirm",
        ):
            self.assertNotIn(forbidden, plain)

    def test_six_round_detail_lists_compact_round_rows(self) -> None:
        record: GameRecord = make_six_round_record()
        plain: str = _detail_plain_for(record, self.catalog, self.options)
        for round_no in range(1, 7):
            self.assertIn(f"R{round_no}\n", plain)
        self.assertIn("R6\n出价\n¥150,000\n¥400,000\n¥400,000\n—", plain)
        self.assertIn("真值藏品（3 件）", plain)
        self.assertNotIn("最终快照", plain)
        self.assertNotIn("道具决策", plain)
        self.assertNotIn("第 6 回合", plain)
        self.assertEqual(plain.count("已退出，无结算与真值藏品"), 0)

    def test_detail_omits_backend_dump_and_technical_ids(self) -> None:
        record: GameRecord = self._stored(GAME_A)
        plain: str = _detail_plain_for(record, self.catalog, self.options)
        for forbidden in (
            "RunConfig",
            "RunProvenance",
            "run_id",
            "game_id",
            "game_index",
            "end_kind",
            "provenance",
            "final_snapshot",
            "players",
            "infos",
            "settlement.final_grid",
            "instrument_decision",
            "condition_evaluation",
            "bid_actions",
            "exit_actions",
            "final_bid_plan",
            "attempt_id",
            "ledger_status",
            "effect_confirmed",
            "dispatch_status",
            "point_method",
            "known_value",
            "unknown_expected_value",
            "reliability",
            "checkpoint",
            "ActionKind",
            "config_alpha",
            "single_cell_average",
            "simple_linear",
            "standard",
            "参数数量",
            _OLD_PROVENANCE_TOKEN,
            "运行溯源",
            "运行配置",
            "每回合结构化数据",
            "累计网格",
            "最终真值网格",
            "玩家（",
            "情报（",
            "道具决策",
            "条件评估",
            "道具动作",
            "举报检查",
            "出价决策",
            "退出决策",
            "最终出价计划",
            "出价动作",
            "退出动作",
            "（settled）",
            "（other_won）",
            "（bid_confirmed）",
            "（exited）",
            "（model_suggested）",
            "winner_name",
            "deal_price",
            "profit_loss",
            "actual_value",
            "bonus",
            "来自结算页真值",
            "不是末回合累计网格",
            "不把缺失值显示为 0",
            "正数为盈利",
            "g1-r1-submit",
            "g1-r1-enter-uncertain",
        ):
            self.assertNotIn(forbidden, plain)

    def test_detail_without_provenance_has_no_collection_notice(self) -> None:
        record: GameRecord = make_no_provenance_record()
        plain: str = _detail_plain_for(record, self.catalog, self.options)
        for token in (
            _OLD_PROVENANCE_TOKEN,
            "provenance",
            "RunProvenance",
            "应用版本",
            "权重摘要",
            "参数数量",
            "参数快照",
        ):
            self.assertNotIn(token, plain)
        for token in (
            "对局详情",
            "购买方",
            "单格均价",
            "标准",
            "简单线性",
            "关键回合",
            "真值藏品（3 件）",
        ):
            self.assertIn(token, plain)

    def test_render_escapes_untrusted_record_and_catalog_text(self) -> None:
        record: GameRecord = self._stored(GAME_A)
        settlement: SettlementObservation | None = record.settlement
        if settlement is None:
            raise AssertionError("夹具 A 缺少 settlement")
        item31: CatalogItem | None = next(
            (item for item in self.catalog.items if item.item_id == 31), None
        )
        if item31 is None:
            raise AssertionError("图鉴缺少 item_id=31")
        bad_winner: str = '<img src=x onerror=alert(1)>购买方'
        bad_model: str = '<script>alert("model")</script>'
        bad_config: str = "<b>配置</b>"
        bad_bidding: str = "<i>出价模型</i>"
        bad_catalog_name: str = '<script>alert("catalog")</script>'
        bad_catalog: JsonCatalog = JsonCatalog(
            [replace(item31, name=bad_catalog_name)]
        )
        bad_record: GameRecord = replace(
            record,
            settlement=replace(settlement, winner_name=bad_winner),
        )
        html_text: str = render_game_detail(
            bad_record,
            bad_catalog,
            local_tz=LOCAL_TZ,
            valuation_model_label=bad_model,
            valuation_config_label=bad_config,
            bidding_model_label=bad_bidding,
        )
        for raw in (
            bad_winner,
            bad_model,
            bad_config,
            bad_bidding,
            bad_catalog_name,
            "<script>",
            "<img src=x",
            "<b>配置</b>",
            "<i>出价模型</i>",
        ):
            self.assertNotIn(raw, html_text)
        for escaped in (
            html_lib.escape(bad_winner, quote=True),
            html_lib.escape(bad_model, quote=True),
            html_lib.escape(bad_config, quote=True),
            html_lib.escape(bad_bidding, quote=True),
            html_lib.escape(bad_catalog_name, quote=True),
        ):
            self.assertIn(escaped, html_text)
        plain: str = _plain_text_from_html(html_text)
        for literal in (
            bad_winner,
            bad_model,
            bad_config,
            bad_bidding,
            bad_catalog_name,
        ):
            self.assertIn(literal, plain)
        self.assertIn("购买方", plain)
        for token in ("老周", "K01模型", "单格均价", "标准", "简单线性"):
            self.assertNotIn(token, plain)

    def test_unknown_catalog_ids_are_not_guessed(self) -> None:
        record: GameRecord = self._stored(GAME_A)
        only_first: JsonCatalog = JsonCatalog([self.catalog.items[0]])
        plain: str = _detail_plain_for(record, only_first, self.options)
        for token in ("#31 未知藏品", "#21 未知藏品", "#11 未知藏品"):
            self.assertIn(token, plain)
        self.assertNotIn("K01模型", plain)

        settlement: SettlementObservation | None = record.settlement
        if settlement is None:
            raise AssertionError("夹具 A 缺少 settlement")
        zero_item = replace(settlement.final_grid[0], item_id=0, value=0)
        zero_record: GameRecord = replace(
            record,
            settlement=replace(settlement, final_grid=(zero_item,)),
        )
        zero_plain: str = _detail_plain_for(zero_record, self.catalog, self.options)
        self.assertIn("#0 未知藏品", zero_plain)
        self.assertIn("未知", zero_plain)

    def test_render_notice_escapes_html(self) -> None:
        html_text: str = render_notice("<b>标题</b>", "<script>alert(1)</script>")
        self.assertNotIn("<script>", html_text)
        self.assertIn("&lt;script&gt;", html_text)
        plain: str = _plain_text_from_html(html_text)
        self.assertIn("<b>标题</b>", plain)
        self.assertIn("<script>alert(1)</script>", plain)


# ---------------------------------------------------------------------------
# 对局数据页
# ---------------------------------------------------------------------------


class TestHistoryPage(_PageTestBase):
    """离屏 PySide6 页面：初始化、筛选、分页、详情、藏品统计、空/错状态。"""

    def test_initial_auto_refresh_populates_sorted_readonly_page(self) -> None:
        page: HistoryPage = self._page()
        table: QTableWidget = self._table(page)
        self.assertEqual(table.rowCount(), 5)
        self.assertEqual(table.columnCount(), len(GAME_TABLE_HEADERS))
        header_texts: list[str] = []
        for column in range(table.columnCount()):
            header_item: QTableWidgetItem | None = table.horizontalHeaderItem(column)
            header_texts.append("" if header_item is None else header_item.text())
        self.assertEqual(header_texts, list(GAME_TABLE_HEADERS))
        self.assertEqual(self._row_ids(table), list(MAIN_RESULT_ORDER))

        # 默认筛选为不限：摘要只留总数，页码/页大小独立在分页工具栏
        self.assertEqual(self._summary_text(page), "共 5 局")
        self.assertEqual(self._page_text(page), "第 1 / 1 页")
        self.assertEqual(self._error_text(page), "")
        self.assertFalse(self._label(page, "error_label").isVisible())
        self.assertFalse(self._button(page, "previous_button").isEnabled())
        self.assertFalse(self._button(page, "next_button").isEnabled())

        # 行内容：本地时间、中文标签、模型选项 label、退出金额“—”
        row_c: list[str] = self._game_row_cells(page, GAME_C)
        self.assertEqual(
            row_c,
            [
                "2026-12-21 00:10:00",
                "海贝场",
                "阿德勒",
                "流拍",
                "¥0",
                "¥900,000",
                "¥0",
                "2",
                "测试估价模型 Beta / Beta 配置",
                "测试出价模型 Beta",
            ],
        )
        row_e: list[str] = self._game_row_cells(page, GAME_E)
        self.assertEqual(row_e[3], "退出")
        self.assertEqual(row_e[4:7], [EMPTY_AMOUNT, EMPTY_AMOUNT, EMPTY_AMOUNT])
        self.assertEqual(row_e[0], "2026-12-20 00:30:00")
        self.assertEqual(self._game_row_cells(page, GAME_B)[6], "-¥200,000")
        self.assertEqual(self._game_row_cells(page, GAME_A)[6], "+¥80,000")

        # game_id 保存在第 0 列 UserRole
        first_item: QTableWidgetItem | None = table.item(0, 0)
        if first_item is None:
            raise AssertionError("首行缺少第 0 列")
        self.assertEqual(first_item.data(Qt.ItemDataRole.UserRole), GAME_C)
        self.assertEqual(first_item.toolTip(), "")
        self.assertEqual(table.toolTip(), "")

        # 只读/整行选择
        self.assertEqual(table.editTriggers(), QAbstractItemView.EditTrigger.NoEditTriggers)
        self.assertEqual(
            table.selectionBehavior(), QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.assertEqual(
            table.selectionMode(), QAbstractItemView.SelectionMode.SingleSelection
        )
        for column in range(table.columnCount()):
            item: QTableWidgetItem | None = table.item(0, column)
            if item is not None:
                self.assertFalse(bool(item.flags() & Qt.ItemFlag.ItemIsEditable))
        self.assertTrue(self._browser(page).isReadOnly())

        # 默认控件状态
        self.assertEqual(self._combo(page, "venue_combo").currentIndex(), 0)
        self.assertEqual(self._combo(page, "outcome_combo").currentIndex(), 0)
        self.assertEqual(self._combo(page, "page_size_combo").currentIndex(), 0)
        page_size_texts: list[str] = [
            self._combo(page, "page_size_combo").itemText(i)
            for i in range(self._combo(page, "page_size_combo").count())
        ]
        self.assertEqual(page_size_texts, ["20 条/页", "50 条/页", "100 条/页"])
        for name in (
            "finished_from_date",
            "finished_to_date",
            "started_from_date",
            "started_to_date",
        ):
            edit: QDateEdit = self._date_edit(page, name)
            self.assertEqual(edit.date(), edit.minimumDate())
            self.assertEqual(edit.specialValueText(), "不限")
        for name in (
            "deal_price_min_edit",
            "deal_price_max_edit",
            "actual_value_min_edit",
            "actual_value_max_edit",
            "profit_loss_min_edit",
            "profit_loss_max_edit",
        ):
            self.assertEqual(self._line_edit(page, name).text(), "")

        # 未选行：详情提示
        self.assertIn(DETAIL_PLACEHOLDER_TEXT, self._detail_plain(page))
        self.assertEqual(self._browser(page).toPlainText().strip() != "", True)
        self.assertEqual(self._browser(page).toolTip(), "")

        # 真值藏品统计（同筛选全部匹配对局；未知 id 显示“#999 未知藏品”）
        occ_table: QTableWidget = self._table(page, "occurrences_table")
        self.assertEqual(occ_table.rowCount(), 4)
        self.assertEqual(occ_table.columnCount(), len(OCCURRENCE_TABLE_HEADERS))
        self.assertEqual(occ_table.editTriggers(), QAbstractItemView.EditTrigger.NoEditTriggers)
        occ_rows: list[list[str]] = self._occurrence_rows(page)
        catalog_names: dict[int, str] = {item.item_id: item.name for item in self.catalog.items}
        self.assertEqual(
            occ_rows,
            [
                [catalog_names[11], "4", "4"],
                [catalog_names[21], "4", "4"],
                [catalog_names[31], "4", "4"],
                ["#999 未知藏品", "1", "1"],
            ],
        )
        self.assertEqual(self._label(page, "occurrences_label").text(), "4 种 · 13 件")
        self.assertEqual(occ_table.toolTip(), "")

    def test_compact_filter_layout_and_pager_toolbar(self) -> None:
        page: HistoryPage = self._page()
        page.resize(1120, 700)
        self.app.processEvents()

        filter_frame: QFrame | None = page.findChild(QFrame, "history_filter")
        if filter_frame is None:
            raise AssertionError("缺少 history_filter 容器")
        self.assertEqual(filter_frame.objectName(), "history_filter")
        filter_layout = filter_frame.layout()
        self.assertIsNotNone(filter_layout)
        if filter_layout is None:
            return
        # 四行筛选；按钮行已取消，刷新移到分页工具栏。
        self.assertEqual(filter_layout.count(), 4)
        self.assertIsNone(filter_frame.findChild(QPushButton, "refresh_button"))
        filter_button_texts: list[str] = [
            button.text() for button in filter_frame.findChildren(QPushButton)
        ]
        self.assertIn("查询", filter_button_texts)
        self.assertIn("重置", filter_button_texts)
        self.assertNotIn("刷新", filter_button_texts)
        self.assertEqual(self._button(page, "refresh_button").text(), "刷新")

        # 1120 宽下所有直接子控件都在筛选容器可见范围内，无水平溢出。
        for child in filter_frame.findChildren(QWidget):
            if child.parentWidget() is filter_frame:
                self.assertGreaterEqual(child.geometry().left(), 0)
                self.assertLessEqual(
                    child.geometry().right(), filter_frame.width() - 1
                )
        filter_labels: list[str] = [
            label.text() for label in filter_frame.findChildren(QLabel)
        ]
        self.assertIn("场地效果", filter_labels)
        self.assertNotIn("场地 buff", filter_labels)

        # 紧凑固定宽度，且日期输入仍是 QDateEdit、金额仍是 QLineEdit。
        for name in (
            "finished_from_date",
            "finished_to_date",
            "started_from_date",
            "started_to_date",
        ):
            self.assertEqual(self._date_edit(page, name).width(), 114)
        for name in (
            "deal_price_min_edit",
            "deal_price_max_edit",
            "actual_value_min_edit",
            "actual_value_max_edit",
            "profit_loss_min_edit",
            "profit_loss_max_edit",
        ):
            self.assertEqual(self._line_edit(page, name).width(), 88)
        self.assertEqual(self._combo(page, "valuation_model_combo").width(), 176)
        self.assertEqual(self._combo(page, "valuation_config_combo").width(), 160)
        self.assertEqual(self._combo(page, "bidding_model_combo").width(), 160)

        # 摘要只保留总数；分页信息全部在工具栏。
        self.assertEqual(self._summary_text(page), "共 5 局")
        self.assertEqual(self._page_text(page), "第 1 / 1 页")
        self.assertEqual(
            self._combo(page, "page_size_combo").currentText(), "20 条/页"
        )

        # 用户可见控件不再带解释性长 tooltip 或内部 ID。
        for name in (
            "finished_from_date",
            "finished_to_date",
            "started_from_date",
            "started_to_date",
            "venue_combo",
            "assistant_combo",
            "box_combo",
            "buff_combo",
            "outcome_combo",
            "valuation_model_combo",
            "valuation_config_combo",
            "bidding_model_combo",
            "deal_price_min_edit",
            "deal_price_max_edit",
            "actual_value_min_edit",
            "actual_value_max_edit",
            "profit_loss_min_edit",
            "profit_loss_max_edit",
            "query_button",
            "reset_button",
            "refresh_button",
            "page_size_combo",
            "previous_button",
            "next_button",
            "table",
            "detail_browser",
            "occurrences_table",
            "summary_label",
            "page_label",
            "occurrences_label",
        ):
            widget: QWidget | None = page.findChild(QWidget, name)
            if widget is None:
                raise AssertionError(f"缺少控件：{name}")
            self.assertEqual(widget.toolTip(), "", name)

    def test_empty_library_shows_empty_state_not_error(self) -> None:
        empty_records: tuple[GameRecord, ...] = ()
        empty_store: SqliteGameStore = self._new_store(empty_records)
        empty_service: HistoryService = HistoryService(
            empty_store, self.catalog, local_tz=LOCAL_TZ
        )
        page: HistoryPage = self._page(service=empty_service)
        self.assertEqual(self._table(page).rowCount(), 0)
        self.assertEqual(self._summary_text(page), EMPTY_RESULT_TEXT)
        self.assertEqual(self._page_text(page), "第 0 / 0 页")
        self.assertEqual(self._error_text(page), "")
        self.assertFalse(self._label(page, "error_label").isVisible())
        self.assertEqual(
            self._label(page, "occurrences_label").text(), NO_OCCURRENCES_TEXT
        )
        self.assertEqual(self._table(page, "occurrences_table").rowCount(), 0)
        self.assertIn(DETAIL_EMPTY_RESULT_TEXT, self._detail_plain(page))
        self.assertFalse(self._button(page, "previous_button").isEnabled())
        self.assertFalse(self._button(page, "next_button").isEnabled())
        # 再次查询/刷新仍保持空态，不会变成错误或崩溃
        self._query(page)
        self.assertEqual(self._summary_text(page), EMPTY_RESULT_TEXT)
        self.assertEqual(self._page_text(page), "第 0 / 0 页")
        self.assertEqual(self._error_text(page), "")
        page.refresh()
        self.app.processEvents()
        self.assertEqual(self._summary_text(page), EMPTY_RESULT_TEXT)
        self.assertEqual(self._page_text(page), "第 0 / 0 页")
        self.assertEqual(self._table(page).rowCount(), 0)

    def test_row_selection_renders_compact_detail_and_clears_errors(self) -> None:
        page: HistoryPage = self._page()
        self._select_game(page, GAME_A)
        plain: str = self._detail_plain(page)
        self.assertEqual(self._error_text(page), "")
        for token in (
            "对局详情",
            "对局摘要",
            "他人获胜",
            "开始时间",
            "2026-12-20 11:55",
            "完成时间",
            "2026-12-20 12:05",
            "购买方",
            "老周",
            "成交价",
            "¥1,000,000",
            "实际价值",
            "¥1,080,000",
            "收益",
            "+¥80,000",
            "奖励金",
            "¥12,345",
            "对局设置",
            "珊瑚场",
            "哈尼娅",
            "高级泛用仪器组",
            "单格均价",
            "标准",
            "简单线性",
            "关键回合",
            "二格均价仪器",
            "大型鉴定仪器",
            "真值藏品（3 件）",
            "K01模型",
            "未知门禁卡",
        ):
            self.assertIn(token, plain)
        for forbidden in (
            GAME_A,
            RUN_ID,
            "UTC",
            "single_cell_average",
            "simple_linear",
            "standard",
            "config_alpha",
            "RunConfig",
            "RunProvenance",
            "g1-r1-enter-uncertain",
            "金额回读不一致",
            "结算（settlement）",
            "成交价（deal_price）",
            "收益（profit_loss",
            "+12.5%",
            "K01模型（#31）",
            "未知门禁卡（#11）",
        ):
            self.assertNotIn(forbidden, plain)

        # 点击退出行：退出不伪造结算、不展示真值
        self._select_game(page, GAME_E)
        exit_plain: str = self._detail_plain(page)
        self.assertEqual(exit_plain.count(EXITED_NOTICE_TOKEN), 1)
        for token in (
            "结果\n退出",
            EXITED_NOTICE_TOKEN,
            "R1\n出价\n¥120,000\n¥1,200,000\n¥1,000,000\n二格均价仪器",
            "R2\n退出 · 模型建议退出\n¥150,000\n¥50,000（建议退出）\n—\n—",
        ):
            self.assertIn(token, exit_plain)
        for forbidden in (
            "购买方",
            "成交价",
            "实际价值",
            "收益",
            "奖励金",
            "藏品名称",
            "品质",
            "真值藏品（",
            "g2-r2-confirm-exit",
            _OLD_EXITED_TOKEN,
            "¥0",
            "+¥",
            "-¥",
        ):
            self.assertNotIn(forbidden, exit_plain)
        self.assertEqual(self._error_text(page), "")

        # 点回正常行：详情刷新且错误保持清空
        self._select_game(page, GAME_C)
        c_plain: str = self._detail_plain(page)
        self.assertIn("流拍", c_plain)
        self.assertIn("¥900,000", c_plain)
        self.assertIn("购买方\n无", c_plain)
        self.assertIn("未知门禁卡", c_plain)
        self.assertIn("#999 未知藏品", c_plain)
        self.assertIn("测试估价模型 Beta", c_plain)
        self.assertNotIn("未知门禁卡（#11）", c_plain)
        self.assertEqual(self._error_text(page), "")

    def test_missing_detail_and_detail_read_error(self) -> None:
        missing_service: HistoryService = HistoryService(
            _MissingDetailReader(self.store), self.catalog, local_tz=LOCAL_TZ
        )
        page: HistoryPage = self._page(service=missing_service)
        self.assertEqual(self._table(page).rowCount(), 5)
        self._select_game(page, GAME_A)
        plain: str = self._detail_plain(page)
        self.assertIn("未找到对局", plain)
        self.assertIn("可能已被清理或不存在", plain)
        self.assertNotIn(GAME_A, plain)
        self.assertEqual(self._error_text(page), "")
        self.assertEqual(self._table(page).rowCount(), 5)

        faulty_service: HistoryService = HistoryService(
            _FaultyDetailReader(self.store), self.catalog, local_tz=LOCAL_TZ
        )
        error_page: HistoryPage = self._page(service=faulty_service)
        self.assertEqual(self._table(error_page).rowCount(), 5)
        self._select_game(error_page, GAME_B)
        self.assertIn("读取对局详情失败", self._error_text(error_page))
        self.assertIn("模拟详情损坏", self._error_text(error_page))
        self.assertTrue(self._label(error_page, "error_label").isVisible())
        self.assertIn("读取对局详情失败", self._detail_plain(error_page))
        self.assertEqual(self._table(error_page).rowCount(), 5)
        # 再点另一行仍正常进入错误态，不崩溃、列表不清空
        self._select_game(error_page, GAME_A)
        self.assertIn("模拟详情损坏", self._error_text(error_page))
        self.assertEqual(self._table(error_page).rowCount(), 5)

    def test_enum_combo_filters_and_reset(self) -> None:
        page: HistoryPage = self._page()
        cases: tuple[tuple[str, str, list[str]], ...] = (
            ("venue_combo", Venue.CORAL.value, [GAME_B, GAME_A, GAME_E]),
            ("venue_combo", Venue.SEA_SHELL.value, [GAME_C]),
            ("assistant_combo", AssistantRole.ADLER.value, [GAME_C, GAME_D]),
            ("assistant_combo", AssistantRole.HANIYA.value, [GAME_B, GAME_A, GAME_E]),
            ("box_combo", BoxType.CORAL_MECHANICAL.value, [GAME_A, GAME_E]),
            ("box_combo", BoxType.PEARL_BRIGHT.value, [GAME_D]),
            ("buff_combo", FieldBuff.DARK.value, [GAME_D]),
            ("buff_combo", FieldBuff.GOLD_DOUBLE.value, [GAME_A, GAME_E]),
            ("outcome_combo", outcome_label(HistoryOutcome.SELF_WON), [GAME_B]),
            ("outcome_combo", outcome_label(HistoryOutcome.OTHER_WON), [GAME_A, GAME_D]),
            ("outcome_combo", outcome_label(HistoryOutcome.NO_SALE), [GAME_C]),
            ("outcome_combo", outcome_label(HistoryOutcome.EXITED), [GAME_E]),
            ("valuation_model_combo", "单格均价", [GAME_B, GAME_A, GAME_E, GAME_D]),
            ("valuation_model_combo", "测试估价模型 Beta", [GAME_C]),
            ("valuation_config_combo", "激进", [GAME_B]),
            ("valuation_config_combo", "Beta 配置", [GAME_C]),
            ("bidding_model_combo", "简单线性", [GAME_B, GAME_A, GAME_E, GAME_D]),
            ("bidding_model_combo", "测试出价模型 Beta", [GAME_C]),
        )
        for combo_name, combo_text, expected in cases:
            with self.subTest(combo=combo_name, text=combo_text):
                self._click(page, "reset_button")
                self._select_combo(page, combo_name, combo_text)
                self._query(page)
                self.assertEqual(
                    self._row_ids(self._table(page)), expected, f"{combo_name}={combo_text}"
                )
                self.assertEqual(self._summary_text(page), f"共 {len(expected)} 局")
                self.assertEqual(self._page_text(page), "第 1 / 1 页")
                self.assertEqual(self._error_text(page), "")
                self.assertFalse(self._label(page, "error_label").isVisible())

        # 重置：表单全部回到默认、列表恢复全部 5 局
        self._click(page, "reset_button")
        self.assertEqual(self._row_ids(self._table(page)), list(MAIN_RESULT_ORDER))
        for combo_name in (
            "venue_combo",
            "assistant_combo",
            "box_combo",
            "buff_combo",
            "outcome_combo",
            "valuation_model_combo",
            "valuation_config_combo",
            "bidding_model_combo",
        ):
            self.assertEqual(self._combo(page, combo_name).currentIndex(), 0, combo_name)
        for edit_name in (
            "deal_price_min_edit",
            "deal_price_max_edit",
            "actual_value_min_edit",
            "actual_value_max_edit",
            "profit_loss_min_edit",
            "profit_loss_max_edit",
        ):
            self.assertEqual(self._line_edit(page, edit_name).text(), "", edit_name)
        self.assertEqual(self._summary_text(page), "共 5 局")
        self.assertEqual(self._page_text(page), "第 1 / 1 页")

    def test_reset_clears_all_filter_kinds_and_error(self) -> None:
        page: HistoryPage = self._page()
        self._select_combo(page, "venue_combo", Venue.CORAL.value)
        self._select_combo(page, "assistant_combo", AssistantRole.HANIYA.value)
        self._select_combo(page, "box_combo", BoxType.CORAL_MECHANICAL.value)
        self._select_combo(page, "buff_combo", FieldBuff.GOLD_DOUBLE.value)
        self._select_combo(page, "outcome_combo", outcome_label(HistoryOutcome.OTHER_WON))
        self._select_combo(page, "valuation_model_combo", "单格均价")
        self._select_combo(page, "valuation_config_combo", "标准")
        self._select_combo(page, "bidding_model_combo", "简单线性")
        self._set_date(page, "finished_from_date", date(2026, 12, 20))
        self._set_date(page, "finished_to_date", date(2026, 12, 21))
        self._set_date(page, "started_from_date", date(2026, 12, 19))
        self._set_date(page, "started_to_date", date(2026, 12, 21))
        self._line_edit(page, "deal_price_min_edit").setText("1000000")
        self._line_edit(page, "deal_price_max_edit").setText("2000000")
        self._line_edit(page, "actual_value_min_edit").setText("1000000")
        self._line_edit(page, "actual_value_max_edit").setText("2000000")
        self._line_edit(page, "profit_loss_min_edit").setText("0")
        self._line_edit(page, "profit_loss_max_edit").setText("100000")
        self._query(page)
        self.assertEqual(self._error_text(page), "")
        self.assertEqual(self._row_ids(self._table(page)), [GAME_A])
        self._click(page, "reset_button")
        self.assertEqual(self._row_ids(self._table(page)), list(MAIN_RESULT_ORDER))
        for name in (
            "finished_from_date",
            "finished_to_date",
            "started_from_date",
            "started_to_date",
        ):
            edit: QDateEdit = self._date_edit(page, name)
            self.assertEqual(edit.date(), edit.minimumDate(), name)
        self.assertEqual(self._error_text(page), "")
        self.assertFalse(self._label(page, "error_label").isVisible())

    def test_combined_filters_and_empty_state_are_distinct(self) -> None:
        page: HistoryPage = self._page()
        self._select_combo(page, "venue_combo", Venue.CORAL.value)
        self._select_combo(page, "outcome_combo", outcome_label(HistoryOutcome.OTHER_WON))
        self._query(page)
        self.assertEqual(self._row_ids(self._table(page)), [GAME_A])
        self.assertEqual(self._summary_text(page), "共 1 局")
        self.assertEqual(self._page_text(page), "第 1 / 1 页")

        # 无结果：明确空态，不是错误态
        self._click(page, "reset_button")
        self._select_combo(page, "venue_combo", Venue.PEARL.value)
        self._select_combo(page, "outcome_combo", outcome_label(HistoryOutcome.SELF_WON))
        self._query(page)
        self.assertEqual(self._table(page).rowCount(), 0)
        self.assertEqual(self._summary_text(page), EMPTY_RESULT_TEXT)
        self.assertEqual(self._page_text(page), "第 0 / 0 页")
        self.assertEqual(self._error_text(page), "")
        self.assertFalse(self._label(page, "error_label").isVisible())
        self.assertEqual(self._label(page, "occurrences_label").text(), NO_OCCURRENCES_TEXT)
        self.assertEqual(self._table(page, "occurrences_table").rowCount(), 0)
        self.assertIn(DETAIL_EMPTY_RESULT_TEXT, self._detail_plain(page))
        self.assertFalse(self._button(page, "previous_button").isEnabled())
        self.assertFalse(self._button(page, "next_button").isEnabled())

        # 重置回到全部
        self._click(page, "reset_button")
        self.assertEqual(self._row_ids(self._table(page)), list(MAIN_RESULT_ORDER))
        self.assertEqual(self._summary_text(page), "共 5 局")
        self.assertEqual(self._page_text(page), "第 1 / 1 页")
        self.assertIn(DETAIL_PLACEHOLDER_TEXT, self._detail_plain(page))
        self.assertEqual(self._label(page, "occurrences_label").text(), "4 种 · 13 件")

    def test_numeric_filters_boundaries_negative_profit_and_zero(self) -> None:
        page: HistoryPage = self._page()

        def set_edit(name: str, text: str) -> None:
            self._line_edit(page, name).setText(text)

        set_edit("profit_loss_min_edit", "-200000")
        set_edit("profit_loss_max_edit", "-150000")
        self._query(page)
        self.assertEqual(self._row_ids(self._table(page)), [GAME_B, GAME_D])
        self.assertEqual(self._line_edit(page, "profit_loss_min_edit").text(), "-200000")
        self.assertEqual(self._line_edit(page, "profit_loss_max_edit").text(), "-150000")

        # 闭区间端点：min=max=-200000 命中 B
        set_edit("profit_loss_max_edit", "-200000")
        self._query(page)
        self.assertEqual(self._row_ids(self._table(page)), [GAME_B])

        # 收益 min=0 含 0 与正收益，且 NULL/EXITED 不匹配
        self._click(page, "reset_button")
        set_edit("profit_loss_min_edit", "0")
        self._query(page)
        self.assertEqual(self._row_ids(self._table(page)), [GAME_C, GAME_A])
        self.assertNotIn(GAME_E, self._row_ids(self._table(page)))

        # 成交价闭区间 1000000..1500000 → A、D
        self._click(page, "reset_button")
        set_edit("deal_price_min_edit", "1000000")
        set_edit("deal_price_max_edit", "1500000")
        self._query(page)
        self.assertEqual(self._row_ids(self._table(page)), [GAME_A, GAME_D])

        # 留空金额范围：退出局仍在；设置成交价 min=0：退出局被 NULL 语义排除
        self._click(page, "reset_button")
        self.assertEqual(self._row_ids(self._table(page)), list(MAIN_RESULT_ORDER))
        set_edit("deal_price_min_edit", "0")
        self._query(page)
        self.assertEqual(self._row_ids(self._table(page)), [GAME_C, GAME_B, GAME_A, GAME_D])
        self.assertNotIn(GAME_E, self._row_ids(self._table(page)))

        # 成交价 max=1000000：流拍 C 的 0 成交价命中
        self._click(page, "reset_button")
        set_edit("deal_price_max_edit", "1000000")
        self._query(page)
        self.assertEqual(self._row_ids(self._table(page)), [GAME_C, GAME_A])

        # 实际价值闭区间 900000..1080000 → C、A
        self._click(page, "reset_button")
        set_edit("actual_value_min_edit", "900000")
        set_edit("actual_value_max_edit", "1080000")
        self._query(page)
        self.assertEqual(self._row_ids(self._table(page)), [GAME_C, GAME_A])

    def test_invalid_numeric_inputs_show_field_errors_and_keep_previous_results(self) -> None:
        page: HistoryPage = self._page()
        baseline: list[str] = list(MAIN_RESULT_ORDER)
        baseline_summary: str = "共 5 局"

        def expect_error(edit_name: str, text: str, *tokens: str) -> None:
            edit: QLineEdit = self._line_edit(page, edit_name)
            edit.setText(text)
            self._query(page)
            message: str = self._error_text(page)
            self.assertIn("筛选条件有误", message)
            for token in tokens:
                self.assertIn(token, message)
            self.assertTrue(self._label(page, "error_label").isVisible())
            # 非法输入不被截断/改写；已有列表保持上次成功结果，不变成空/0
            self.assertEqual(edit.text(), text)
            self.assertEqual(self._row_ids(self._table(page)), baseline)
            self.assertEqual(self._summary_text(page), baseline_summary)
            edit.clear()

        expect_error("deal_price_min_edit", "abc", "成交价最小值", "整数")
        expect_error("deal_price_min_edit", "12.5", "成交价最小值", "整数")
        expect_error("deal_price_min_edit", "-1", "成交价最小值", "不能为负数")
        expect_error("actual_value_max_edit", "-5", "实际价值最大值", "不能为负数")
        expect_error("actual_value_max_edit", "1,000", "实际价值最大值", "整数")
        expect_error("profit_loss_min_edit", "1e5", "收益最小值", "整数")
        expect_error(
            "deal_price_min_edit", str(9223372036854775808), "成交价最小值", "64 位"
        )

        # 区间互斥：min > max 指向范围字段
        self._line_edit(page, "profit_loss_min_edit").setText("100")
        self._line_edit(page, "profit_loss_max_edit").setText("50")
        self._query(page)
        message: str = self._error_text(page)
        self.assertIn("筛选条件有误", message)
        self.assertIn("收益范围", message)
        self.assertIn("最小值不能大于最大值", message)
        self.assertEqual(self._row_ids(self._table(page)), baseline)
        self._line_edit(page, "profit_loss_min_edit").clear()
        self._line_edit(page, "profit_loss_max_edit").clear()

        # 日期 from > to 指向具体字段
        self._set_date(page, "finished_from_date", date(2026, 12, 21))
        self._set_date(page, "finished_to_date", date(2026, 12, 20))
        self._query(page)
        message = self._error_text(page)
        self.assertIn("筛选条件有误", message)
        self.assertIn("完成日期", message)
        self.assertIn("不能晚于", message)
        self.assertEqual(self._row_ids(self._table(page)), baseline)
        self._clear_date(page, "finished_from_date")
        self._clear_date(page, "finished_to_date")

        self._set_date(page, "started_from_date", date(2026, 12, 22))
        self._set_date(page, "started_to_date", date(2026, 12, 21))
        self._query(page)
        message = self._error_text(page)
        self.assertIn("开始日期", message)
        self.assertIn("不能晚于", message)
        self._clear_date(page, "started_from_date")
        self._clear_date(page, "started_to_date")

        # 合法输入后恢复正常查询；重置也清掉错误提示
        self._line_edit(page, "profit_loss_min_edit").setText("-200000")
        self._line_edit(page, "profit_loss_max_edit").setText("-150000")
        self._query(page)
        self.assertEqual(self._row_ids(self._table(page)), [GAME_B, GAME_D])
        self.assertEqual(self._error_text(page), "")
        self.assertFalse(self._label(page, "error_label").isVisible())
        self._click(page, "reset_button")
        self.assertEqual(self._row_ids(self._table(page)), list(MAIN_RESULT_ORDER))
        self.assertEqual(self._error_text(page), "")

    def test_date_filters_use_local_natural_day(self) -> None:
        page: HistoryPage = self._page()

        def query_finished(from_day: date | None, to_day: date | None) -> list[str]:
            self._click(page, "reset_button")
            if from_day is not None:
                self._set_date(page, "finished_from_date", from_day)
            if to_day is not None:
                self._set_date(page, "finished_to_date", to_day)
            self._query(page)
            self.assertEqual(self._error_text(page), "")
            return self._row_ids(self._table(page))

        # 本地 12-20 整天：含本地 00:30 的 E，不含 UTC 12-20 16:10 / 本地 12-21 的 C
        self.assertEqual(
            query_finished(date(2026, 12, 20), date(2026, 12, 20)),
            [GAME_B, GAME_A, GAME_E],
        )
        self.assertEqual(
            query_finished(date(2026, 12, 20), None),
            [GAME_C, GAME_B, GAME_A, GAME_E],
        )
        self.assertEqual(
            query_finished(None, date(2026, 12, 20)),
            [GAME_B, GAME_A, GAME_E, GAME_D],
        )
        self.assertEqual(query_finished(date(2026, 12, 21), None), [GAME_C])
        self.assertEqual(query_finished(None, date(2026, 12, 19)), [GAME_D])

        # 开始日期（与完成日期不同字段）
        def query_started(from_day: date | None, to_day: date | None) -> list[str]:
            self._click(page, "reset_button")
            if from_day is not None:
                self._set_date(page, "started_from_date", from_day)
            if to_day is not None:
                self._set_date(page, "started_to_date", to_day)
            self._query(page)
            self.assertEqual(self._error_text(page), "")
            return self._row_ids(self._table(page))

        self.assertEqual(
            query_started(date(2026, 12, 19), date(2026, 12, 19)), [GAME_E, GAME_D]
        )
        self.assertEqual(query_started(date(2026, 12, 20), None), [GAME_C, GAME_B, GAME_A])
        self.assertEqual(
            query_started(None, date(2026, 12, 20)), [GAME_B, GAME_A, GAME_E, GAME_D]
        )
        # 日期 + 结果组合：本地 12-20 完成的退出局 E
        self._click(page, "reset_button")
        self._set_date(page, "finished_from_date", date(2026, 12, 20))
        self._set_date(page, "finished_to_date", date(2026, 12, 20))
        self._select_combo(page, "outcome_combo", outcome_label(HistoryOutcome.EXITED))
        self._query(page)
        self.assertEqual(self._row_ids(self._table(page)), [GAME_E])

        # 清空日期（回到“不限”）恢复全部
        self._click(page, "reset_button")
        self.assertEqual(self._row_ids(self._table(page)), list(MAIN_RESULT_ORDER))
        self.assertEqual(self._date_edit(page, "finished_from_date").date(), self._date_edit(page, "finished_from_date").minimumDate())

    def test_occurrences_follow_filter_and_errors_are_separate(self) -> None:
        page: HistoryPage = self._page()
        self._select_combo(page, "outcome_combo", outcome_label(HistoryOutcome.OTHER_WON))
        self._query(page)
        self.assertEqual(self._row_ids(self._table(page)), [GAME_A, GAME_D])
        occ_rows: list[list[str]] = self._occurrence_rows(page)
        catalog_names: dict[int, str] = {item.item_id: item.name for item in self.catalog.items}
        self.assertEqual(
            [row[0] for row in occ_rows],
            [catalog_names[11], catalog_names[21], catalog_names[31]],
        )
        self.assertEqual([row[1:] for row in occ_rows], [["2", "2"], ["2", "2"], ["2", "2"]])
        self.assertEqual(self._table(page, "occurrences_table").rowCount(), 3)
        self.assertEqual(self._label(page, "occurrences_label").text(), "3 种 · 6 件")

        self._select_combo(page, "outcome_combo", outcome_label(HistoryOutcome.EXITED))
        self._query(page)
        self.assertEqual(self._row_ids(self._table(page)), [GAME_E])
        self.assertEqual(self._table(page, "occurrences_table").rowCount(), 0)
        self.assertEqual(self._label(page, "occurrences_label").text(), NO_OCCURRENCES_TEXT)

        # 统计失败：列表仍显示，错误单独在 occurrences_label 显示，error_label 为空
        faulty_reader: _FlakyOccurrencesReader = _FlakyOccurrencesReader(self.store)
        faulty_service: HistoryService = HistoryService(
            faulty_reader, self.catalog, local_tz=LOCAL_TZ
        )
        error_page: HistoryPage = self._page(service=faulty_service)
        self.assertEqual(self._table(error_page).rowCount(), 5)
        self.assertEqual(self._error_text(error_page), "")
        self.assertFalse(self._label(error_page, "error_label").isVisible())
        occ_message: str = self._label(error_page, "occurrences_label").text()
        self.assertIn("藏品统计失败", occ_message)
        self.assertIn("模拟藏品统计故障", occ_message)
        self.assertEqual(self._table(error_page, "occurrences_table").rowCount(), 0)
        self.assertEqual(self._table(error_page).rowCount(), 5)
        # 统计恢复后刷新即可看到真值统计（不要求重新查询）
        faulty_reader.fail_occurrences = False
        self._click(error_page, "refresh_button")
        self.assertEqual(self._table(error_page).rowCount(), 5)
        self.assertEqual(self._table(error_page, "occurrences_table").rowCount(), 4)
        self.assertNotIn("藏品统计失败", self._label(error_page, "occurrences_label").text())

    def test_query_error_state_recovery_and_bad_sqlite_data(self) -> None:
        faulty_reader: _FlakyListReader = _FlakyListReader(self.store)
        faulty_service: HistoryService = HistoryService(
            faulty_reader, self.catalog, local_tz=LOCAL_TZ
        )
        # 构造时自动刷新即遇到故障：异常不能抛出，应进入错误态
        page: HistoryPage = self._page(service=faulty_service)
        message: str = self._error_text(page)
        self.assertTrue(message.startswith("查询历史失败："))
        self.assertIn("模拟列表故障", message)
        self.assertTrue(self._label(page, "error_label").isVisible())
        self.assertEqual(self._summary_text(page), SUMMARY_ERROR_TEXT)
        self.assertEqual(self._page_text(page), "第 0 / 0 页")
        self.assertEqual(self._table(page).rowCount(), 0)
        self.assertEqual(self._label(page, "occurrences_label").text(), OCCURRENCES_UNAVAILABLE_TEXT)
        self.assertEqual(self._table(page, "occurrences_table").rowCount(), 0)
        self.assertIn("查询历史失败", self._detail_plain(page))
        self.assertFalse(self._button(page, "previous_button").isEnabled())
        self.assertFalse(self._button(page, "next_button").isEnabled())

        # 故障恢复：刷新后数据回来、错误态清空
        faulty_reader.fail_list = False
        self._click(page, "refresh_button")
        self.assertEqual(self._table(page).rowCount(), 5)
        self.assertEqual(self._row_ids(self._table(page)), list(MAIN_RESULT_ORDER))
        self.assertEqual(self._summary_text(page), "共 5 局")
        self.assertEqual(self._page_text(page), "第 1 / 1 页")
        self.assertEqual(self._error_text(page), "")
        self.assertFalse(self._label(page, "error_label").isVisible())
        self.assertEqual(self._table(page, "occurrences_table").rowCount(), 4)

        # 查询按钮再次触发故障：清空列表/统计并报错，不保留陈旧数据
        faulty_reader.fail_list = True
        self._query(page)
        self.assertTrue(self._error_text(page).startswith("查询历史失败："))
        self.assertEqual(self._summary_text(page), SUMMARY_ERROR_TEXT)
        self.assertEqual(self._page_text(page), "第 0 / 0 页")
        self.assertEqual(self._table(page).rowCount(), 0)
        self.assertEqual(self._table(page, "occurrences_table").rowCount(), 0)
        self.assertEqual(self._label(page, "occurrences_label").text(), OCCURRENCES_UNAVAILABLE_TEXT)
        self.assertNotEqual(self._summary_text(page), EMPTY_RESULT_TEXT)

    def test_real_corrupted_sqlite_data_shows_error_not_empty(self) -> None:
        # 先正常构造一次，确认库原本可读
        healthy_page: HistoryPage = self._page()
        self.assertEqual(self._table(healthy_page).rowCount(), 5)

        # 用独立连接把一局的结果改成未知枚举，制造真实坏数据
        # （表上有 CHECK 约束；测试连接临时关闭约束检查以模拟被外部破坏的旧库/坏库）
        connection: sqlite3.Connection = sqlite3.connect(str(self.database_path))
        try:
            connection.execute("PRAGMA ignore_check_constraints = ON")
            connection.execute(
                "UPDATE games SET result = ? WHERE game_id = ?",
                ("not_a_result", GAME_A),
            )
            connection.commit()
        finally:
            connection.close()
        self._click(healthy_page, "refresh_button")
        message: str = self._error_text(healthy_page)
        self.assertTrue(message.startswith("查询历史失败："), message)
        self.assertGreater(len(message), len("查询历史失败："))
        self.assertTrue(self._label(healthy_page, "error_label").isVisible())
        self.assertEqual(self._summary_text(healthy_page), SUMMARY_ERROR_TEXT)
        self.assertEqual(self._page_text(healthy_page), "第 0 / 0 页")
        self.assertEqual(self._table(healthy_page).rowCount(), 0)
        self.assertNotEqual(self._summary_text(healthy_page), EMPTY_RESULT_TEXT)
        self.assertEqual(self._label(healthy_page, "occurrences_label").text(), OCCURRENCES_UNAVAILABLE_TEXT)
        self.assertIn("查询历史失败", self._detail_plain(healthy_page))

        # 修好库后刷新恢复
        connection = sqlite3.connect(str(self.database_path))
        try:
            connection.execute("PRAGMA ignore_check_constraints = ON")
            connection.execute(
                "UPDATE games SET result = ? WHERE game_id = ?",
                ("other_won", GAME_A),
            )
            connection.commit()
        finally:
            connection.close()
        self._click(healthy_page, "refresh_button")
        self.assertEqual(self._error_text(healthy_page), "")
        self.assertEqual(self._table(healthy_page).rowCount(), 5)

    def test_refresh_uses_active_filter_and_sees_new_records(self) -> None:
        page: HistoryPage = self._page()
        self._select_combo(page, "outcome_combo", outcome_label(HistoryOutcome.EXITED))
        self._query(page)
        self.assertEqual(self._row_ids(self._table(page)), [GAME_E])
        self.assertEqual(self._summary_text(page), "共 1 局")
        self.assertEqual(self._page_text(page), "第 1 / 1 页")

        save_records(self.store, (_make_new_exit_record(),))
        page.refresh()
        self.app.processEvents()
        self.assertEqual(self._row_ids(self._table(page)), ["game-history-e2", GAME_E])
        self.assertEqual(self._summary_text(page), "共 2 局")
        self.assertEqual(self._page_text(page), "第 1 / 1 页")
        self.assertEqual(self._error_text(page), "")

        # 未提交的表单改动不参与 refresh（仍使用已生效的 EXITED 筛选）
        self._select_combo(page, "outcome_combo", outcome_label(HistoryOutcome.SELF_WON))
        page.refresh()
        self.app.processEvents()
        self.assertEqual(self._row_ids(self._table(page)), ["game-history-e2", GAME_E])
        self.assertEqual(self._summary_text(page), "共 2 局")
        self.assertEqual(self._page_text(page), "第 1 / 1 页")
        self.assertEqual(self._combo(page, "outcome_combo").currentText(), "我方获胜")

        # 重置后看到全部 6 局（含新增的退出局）
        self._click(page, "reset_button")
        self.assertEqual(
            self._row_ids(self._table(page)),
            ["game-history-e2", GAME_C, GAME_B, GAME_A, GAME_E, GAME_D],
        )
        self.assertEqual(self._summary_text(page), "共 6 局")
        self.assertEqual(self._page_text(page), "第 1 / 1 页")

    def test_enter_key_in_numeric_field_triggers_query(self) -> None:
        page: HistoryPage = self._page()
        edit: QLineEdit = self._line_edit(page, "profit_loss_min_edit")
        edit.setText("0")
        edit.returnPressed.emit()
        self.app.processEvents()
        self.assertEqual(self._row_ids(self._table(page)), [GAME_C, GAME_A])
        self.assertEqual(self._error_text(page), "")

    def test_pagination_keeps_active_filter_and_page_size(self) -> None:
        paging_store: SqliteGameStore = self._new_store(build_pagination_dataset())
        paging_service: HistoryService = HistoryService(
            paging_store, self.catalog, local_tz=LOCAL_TZ
        )
        page: HistoryPage = self._page(service=paging_service)
        table: QTableWidget = self._table(page)
        self.assertEqual(table.rowCount(), 20)
        self.assertEqual(self._summary_text(page), "共 25 局")
        self.assertEqual(self._page_text(page), "第 1 / 2 页")
        self.assertFalse(self._button(page, "previous_button").isEnabled())
        self.assertTrue(self._button(page, "next_button").isEnabled())
        page1_ids: list[str] = self._row_ids(table)
        self.assertEqual(page1_ids[0], "page-coral-03")
        self.assertEqual(page1_ids[1], "page-coral-02")
        self.assertEqual(page1_ids[2], "page-coral-01")
        self.assertEqual(page1_ids[3], "page-shell-22")
        self.assertEqual(page1_ids[19], "page-shell-06")

        # 未提交的场地改动（海贝场）不应在翻页时生效
        self._select_combo(page, "venue_combo", Venue.SEA_SHELL.value)
        self._click(page, "next_button")
        self.assertEqual(table.rowCount(), 5)
        self.assertEqual(
            self._row_ids(table),
            [
                "page-shell-05",
                "page-shell-04",
                "page-shell-03",
                "page-shell-02",
                "page-shell-01",
            ],
        )
        self.assertEqual(self._summary_text(page), "共 25 局")
        self.assertEqual(self._page_text(page), "第 2 / 2 页")
        self.assertTrue(self._button(page, "previous_button").isEnabled())
        self.assertFalse(self._button(page, "next_button").isEnabled())
        self.assertEqual(self._combo(page, "venue_combo").currentText(), Venue.SEA_SHELL.value)
        self.assertIn(DETAIL_PLACEHOLDER_TEXT, self._detail_plain(page))
        # 已到末页：再点下一页无效
        self._click(page, "next_button")
        self.assertEqual(table.rowCount(), 5)

        self._click(page, "previous_button")
        self.assertEqual(table.rowCount(), 20)
        self.assertEqual(self._row_ids(table), page1_ids)

        # 改每页条数：仍用已生效筛选（全部 25 局，而不是未提交的海贝场 22 局），并回第 1 页
        self._select_combo(page, "page_size_combo", "50 条/页")
        self.assertEqual(self._combo(page, "page_size_combo").currentText(), "50 条/页")
        self.assertEqual(table.rowCount(), 25)
        self.assertEqual(self._summary_text(page), "共 25 局")
        self.assertEqual(self._page_text(page), "第 1 / 1 页")
        self.assertFalse(self._button(page, "previous_button").isEnabled())
        self.assertFalse(self._button(page, "next_button").isEnabled())
        self.assertEqual(self._combo(page, "venue_combo").currentText(), Venue.SEA_SHELL.value)

        # 现在点“查询”才应用海贝场筛选（22 局，每页仍 50 → 一页）
        self._query(page)
        self.assertEqual(table.rowCount(), 22)
        self.assertEqual(self._summary_text(page), "共 22 局")
        self.assertEqual(self._page_text(page), "第 1 / 1 页")
        self.assertFalse(self._button(page, "next_button").isEnabled())

        # 每页改回 20：海贝场 22 局 → 第 1 页 20 条、第 2 页 2 条
        self._select_combo(page, "page_size_combo", "20 条/页")
        self.assertEqual(table.rowCount(), 20)
        self.assertEqual(self._summary_text(page), "共 22 局")
        self.assertEqual(self._page_text(page), "第 1 / 2 页")
        self.assertTrue(self._button(page, "next_button").isEnabled())
        # 未提交的场地改为珊瑚场，再翻页仍按已生效的海贝场筛选
        self._select_combo(page, "venue_combo", Venue.CORAL.value)
        self._click(page, "next_button")
        self.assertEqual(table.rowCount(), 2)
        self.assertEqual(self._row_ids(table), ["page-shell-02", "page-shell-01"])
        self.assertEqual(self._summary_text(page), "共 22 局")
        self.assertEqual(self._page_text(page), "第 2 / 2 页")
        self.assertFalse(self._button(page, "next_button").isEnabled())
        self.assertEqual(self._combo(page, "venue_combo").currentText(), Venue.CORAL.value)

        # 在第 2 页点“查询”：套用表单（海贝场）并回到第 1 页
        self._select_combo(page, "venue_combo", Venue.SEA_SHELL.value)
        self._query(page)
        self.assertEqual(table.rowCount(), 20)
        self.assertEqual(self._summary_text(page), "共 22 局")
        self.assertEqual(self._page_text(page), "第 1 / 2 页")
        self.assertFalse(self._button(page, "previous_button").isEnabled())
        self.assertTrue(self._button(page, "next_button").isEnabled())

        # 重置：清空筛选回全部，页大小保留 20，回第 1 页
        self._click(page, "reset_button")
        self.assertEqual(self._combo(page, "venue_combo").currentIndex(), 0)
        self.assertEqual(self._combo(page, "page_size_combo").currentText(), "20 条/页")
        self.assertEqual(table.rowCount(), 20)
        self.assertEqual(self._summary_text(page), "共 25 局")
        self.assertEqual(self._page_text(page), "第 1 / 2 页")
        self.assertEqual(self._row_ids(table), page1_ids)

    def test_page_size_options_match_module_constant(self) -> None:
        self.assertEqual(PAGE_SIZE_OPTIONS, (20, 50, 100))

    def test_list_combos_and_detail_use_short_model_labels(self) -> None:
        long_options: HistoryFilterOptions = HistoryFilterOptions(
            valuation_models=(
                FilterOption("single_cell_average", "单格均价（single_cell_average）"),
                FilterOption("valuation_beta", "测试估价模型 Beta（valuation_beta）"),
            ),
            valuation_configs=(
                FilterOption("standard", "标准型（standard）"),
                FilterOption("aggressive", "激进型（aggressive）"),
                FilterOption("conservative", "保守型（conservative）"),
                FilterOption("config_beta", "Beta 配置（config_beta）"),
            ),
            bidding_models=(
                FilterOption("simple_linear", "简单线性（simple_linear）"),
                FilterOption("bidding_beta", "测试出价模型 Beta（bidding_beta）"),
            ),
        )
        page: HistoryPage = self._page(options=long_options)
        # 表格单元格用短标签，空间不足时不再被截断成“标准型（stan...”
        self.assertEqual(self._game_row_cells(page, GAME_A)[8], "单格均价 / 标准型")
        self.assertEqual(self._game_row_cells(page, GAME_C)[8], "测试估价模型 Beta / Beta 配置")
        self.assertEqual(self._game_row_cells(page, GAME_A)[9], "简单线性")
        self.assertEqual(self._game_row_cells(page, GAME_C)[9], "测试出价模型 Beta")
        # 下拉框也只显示可读名称，不展示括号里的技术 ID。
        self.assertEqual(
            self._combo(page, "valuation_model_combo").itemText(1),
            "单格均价",
        )
        self.assertEqual(
            self._combo(page, "valuation_config_combo").itemText(1),
            "标准型",
        )
        self.assertEqual(
            self._combo(page, "bidding_model_combo").itemText(1),
            "简单线性",
        )
        # 详情使用显示名，不再回显技术 ID。
        self._select_game(page, GAME_A)
        detail: str = self._detail_plain(page)
        for token in ("单格均价", "标准型", "简单线性"):
            self.assertIn(token, detail)
        for token in ("single_cell_average", "simple_linear", "（standard）"):
            self.assertNotIn(token, detail)


if __name__ == "__main__":
    unittest.main()
