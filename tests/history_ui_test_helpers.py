"""P6 对局数据页测试辅助：真实 GameRecord 数据集、模型筛选选项与离屏 QApplication。

本模块顶层不导入 PySide6（``ensure_qapp`` 内才导入），因此纯 app/history 测试也可
复用这里的数据构造器；UI 测试在调用 ``ensure_qapp`` 前已设置 ``QT_QPA_PLATFORM``。
所有记录都是真实 ``SqliteGameStore`` 可保存/还原的 ``GameRecord``，测试只使用临时
SQLite 文件，不碰 ``data/`` 下的真实历史库。
"""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from nte_auction.app.history import FilterOption, HistoryFilterOptions
from nte_auction.domain.config import RunConfig
from nte_auction.domain.enums import BoxType, GameResult, Venue
from nte_auction.domain.observations import SaveResult, SettlementObservation
from nte_auction.domain.records import GameRecord
from nte_auction.models.bidding import AssistantRole
from nte_auction.models.catalog import Quality
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.geometry import GridPos
from nte_auction.models.valuation.contracts import GridItem
from nte_auction.storage import SqliteGameStore

from tests.storage_test_helpers import (
    config_variant,
    make_exited_record,
    make_minimal_config,
    make_rich_config,
    make_settled_record,
    make_stress_template,
    make_truth_grid_unsorted,
    with_box_buff,
    with_config,
    with_settlement,
)

if TYPE_CHECKING:
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtWidgets import QApplication

LOCAL_TZ: timezone = timezone(timedelta(hours=8), name="Asia/Shanghai")
"""测试用本地时区：固定 +08:00（目标环境 Asia/Shanghai 无夏令时，Windows 无 tzdata）。"""

RUN_ID: str = "run-history-001"

GAME_A: str = "game-history-a"
GAME_B: str = "game-history-b"
GAME_C: str = "game-history-c"
GAME_D: str = "game-history-d"
GAME_E: str = "game-history-e"

MAIN_RESULT_ORDER: tuple[str, ...] = (GAME_C, GAME_B, GAME_A, GAME_E, GAME_D)
"""主数据集按完成时间倒序的 game_id 顺序。"""

PAGINATION_SHELL_COUNT: int = 22
PAGINATION_CORAL_COUNT: int = 3


def local_time(
    year: int, month: int, day: int, hour: int, minute: int, second: int = 0
) -> datetime:
    """构造 +08:00 本地时间对应的 UTC aware ``datetime``（用于精确指定本地日期边界）。"""
    local: datetime = datetime(
        year, month, day, hour, minute, second, tzinfo=LOCAL_TZ
    )
    return local.astimezone(timezone.utc)


def make_test_options() -> HistoryFilterOptions:
    """模拟装配层从模型目录构造的筛选选项（label 为中文展示名）。"""
    return HistoryFilterOptions(
        valuation_models=(
            FilterOption("single_cell_average", "单格均价"),
            FilterOption("valuation_beta", "测试估价模型 Beta"),
        ),
        valuation_configs=(
            FilterOption("standard", "标准"),
            FilterOption("aggressive", "激进"),
            FilterOption("conservative", "保守"),
            FilterOption("config_beta", "Beta 配置"),
        ),
        bidding_models=(
            FilterOption("simple_linear", "简单线性"),
            FilterOption("bidding_beta", "测试出价模型 Beta"),
        ),
    )


def build_main_dataset() -> tuple[GameRecord, ...]:
    """构造 5 局真实记录（a–d 正常结算，e 退出），覆盖全部筛选字段的代表性取值。

    时间均以 +08:00 本地时间给出，特意跨越本地/UTC 日期边界：

    - a：本地 2026-12-20 12:05:30 完成；珊瑚场/哈尼娅；他人获胜；收益 +80,000；
    - b：本地 2026-12-20 23:30:00 完成；珊瑚场/哈尼娅；我方获胜；负收益 -200,000；
    - c：本地 2026-12-21 00:10:00 完成（UTC 仍是 12-20 16:10）；海贝场/阿德勒；流拍；
      模型为 valuation_beta/config_beta/bidding_beta；真值含未知 item_id=999；
    - d：本地 2026-12-19 23:30:00 完成；真珠场/阿德勒；他人获胜；负收益 -150,000；
      场地 buff 天黑了；
    - e：本地 2026-12-20 00:30:00 完成、本地 2026-12-19 23:50:00 开始；退出局，无结算/无真值。
    """

    base_config: RunConfig = make_rich_config()

    a: GameRecord = make_settled_record(
        game_id=GAME_A,
        run_id=RUN_ID,
        game_index=1,
        started_at=local_time(2026, 12, 20, 11, 55, 30),
        finished_at=local_time(2026, 12, 20, 12, 5, 30),
        config=base_config,
        result=GameResult.OTHER_WON,
        winner_name="老周",
        deal_price=1_000_000,
        actual_value=1_080_000,
        profit_loss=80_000,
        bonus=12_345,
    )

    config_b: RunConfig = config_variant(base_config, valuation_config="aggressive")
    b: GameRecord = make_settled_record(
        game_id=GAME_B,
        run_id=RUN_ID,
        game_index=2,
        started_at=local_time(2026, 12, 20, 23, 20, 0),
        finished_at=local_time(2026, 12, 20, 23, 30, 0),
        config=config_b,
        result=GameResult.SELF_WON,
        winner_name="我",
        deal_price=3_000_000,
        actual_value=2_800_000,
        profit_loss=-200_000,
        bonus=0,
    )
    b = with_box_buff(
        b, box=BoxType.CORAL_LEATHER, buff=FieldBuff.PURPLE_DOUBLE
    )

    config_c: RunConfig = config_variant(
        base_config,
        venue=Venue.SEA_SHELL,
        assistant=AssistantRole.ADLER,
        valuation_model_id="valuation_beta",
        valuation_config="config_beta",
        bidding_model_id="bidding_beta",
    )
    truth_c: tuple[GridItem, ...] = make_truth_grid_unsorted() + (
        GridItem(
            display=GridPos(1, 1),
            item_id=999,
            value=123,
            quality=Quality.GREEN,
        ),
    )
    settlement_c: SettlementObservation = SettlementObservation(
        result=GameResult.NO_SALE,
        winner_name="",
        deal_price=0,
        actual_value=900_000,
        profit_loss=0,
        bonus=5_000,
        final_grid=truth_c,
    )
    c: GameRecord = make_settled_record(
        game_id=GAME_C,
        run_id=RUN_ID,
        game_index=3,
        started_at=local_time(2026, 12, 21, 0, 0, 0),
        finished_at=local_time(2026, 12, 21, 0, 10, 0),
        config=config_c,
        result=GameResult.NO_SALE,
        winner_name="",
        deal_price=0,
        actual_value=900_000,
        profit_loss=0,
        bonus=5_000,
    )
    c = with_settlement(c, settlement_c)
    c = with_box_buff(
        with_config(c, config_c), box=BoxType.SHELL_SOAKED, buff=FieldBuff.STANDARD
    )

    config_d: RunConfig = config_variant(
        base_config,
        venue=Venue.PEARL,
        assistant=AssistantRole.ADLER,
        valuation_config="conservative",
    )
    d: GameRecord = make_settled_record(
        game_id=GAME_D,
        run_id=RUN_ID,
        game_index=4,
        started_at=local_time(2026, 12, 19, 23, 20, 0),
        finished_at=local_time(2026, 12, 19, 23, 30, 0),
        config=config_d,
        result=GameResult.OTHER_WON,
        winner_name="阿青",
        deal_price=1_500_000,
        actual_value=1_350_000,
        profit_loss=-150_000,
        bonus=0,
    )
    d = with_box_buff(
        with_config(d, config_d), box=BoxType.PEARL_BRIGHT, buff=FieldBuff.DARK
    )

    config_e: RunConfig = config_variant(
        base_config, venue=Venue.CORAL, assistant=AssistantRole.HANIYA
    )
    e: GameRecord = make_exited_record(
        game_id=GAME_E,
        run_id=RUN_ID,
        game_index=5,
        started_at=local_time(2026, 12, 19, 23, 50, 0),
        finished_at=local_time(2026, 12, 20, 0, 30, 0),
        config=config_e,
    )
    e = with_box_buff(
        e, box=BoxType.CORAL_MECHANICAL, buff=FieldBuff.GOLD_DOUBLE
    )

    return (a, b, c, d, e)


def make_no_provenance_record() -> GameRecord:
    """一局 ``RunConfig.provenance=None`` 的正常结算记录（最小配置，无模型快照）。"""
    base: GameRecord = make_settled_record(
        game_id="game-no-provenance",
        run_id="run-no-provenance",
        game_index=1,
        started_at=local_time(2026, 12, 22, 10, 0, 0),
        finished_at=local_time(2026, 12, 22, 10, 5, 0),
        config=make_minimal_config(),
    )
    return with_config(base, make_minimal_config())


def build_pagination_dataset() -> tuple[GameRecord, ...]:
    """25 局轻量记录：22 局海贝场（较早）+ 3 局珊瑚场（最新），用于分页/保持筛选测试。

    完成时间（UTC）为 2026-12-10 00:00 起：海贝场 p01..p22 依次 +1..22 分钟，
    珊瑚场 c01..c03 为 +101..103 分钟（最新）。
    """
    template: GameRecord = make_stress_template()
    base_time: datetime = datetime(2026, 12, 10, 0, 0, 0, tzinfo=timezone.utc)
    records: list[GameRecord] = []
    for index in range(1, PAGINATION_SHELL_COUNT + 1):
        finished_at: datetime = base_time + timedelta(minutes=index)
        record: GameRecord = replace(
            template,
            game_id=f"page-shell-{index:02d}",
            run_id="run-paging-001",
            game_index=index,
            started_at=finished_at - timedelta(minutes=1),
            finished_at=finished_at,
        )
        records.append(record)
    coral_config: RunConfig = config_variant(make_minimal_config(), venue=Venue.CORAL)
    for offset in range(1, PAGINATION_CORAL_COUNT + 1):
        finished_at = base_time + timedelta(minutes=100 + offset)
        coral_record: GameRecord = with_config(template, coral_config)
        coral_record = replace(
            coral_record,
            game_id=f"page-coral-{offset:02d}",
            run_id="run-paging-001",
            game_index=PAGINATION_SHELL_COUNT + offset,
            started_at=finished_at - timedelta(minutes=1),
            finished_at=finished_at,
        )
        records.append(coral_record)
    return tuple(records)


def save_records(store: SqliteGameStore, records: tuple[GameRecord, ...]) -> None:
    """逐局保存测试记录；任何一局失败立即抛错（真实 SQLite 写入，不吞回执）。"""
    for record in records:
        result: SaveResult = store.save_game(record)
        if not result.ok:
            raise RuntimeError(
                f"保存测试对局失败：{record.game_id}：{result.error or '(无错误信息)'}"
            )


def ensure_qapp() -> QApplication:
    """返回全局唯一 ``QApplication``；默认强制 offscreen，不依赖显示器。"""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    existing: QCoreApplication | None = QApplication.instance()
    if existing is None:
        return QApplication([])
    if isinstance(existing, QApplication):
        return existing
    raise RuntimeError("已有非 QApplication 的 Qt 应用实例，无法创建界面测试环境")
