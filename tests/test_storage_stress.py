"""P5 规模与并发：10000 局保留压力、查询性能预算与线程安全只读快照。"""

from __future__ import annotations

import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from nte_auction.domain.observations import SaveResult
from nte_auction.domain.records import GameRecord
from nte_auction.storage import (
    GameFilter,
    HistoryOutcome,
    IntRange,
    SqliteGameStore,
)

from tests.storage_test_helpers import (
    CHILD_TABLES,
    DEFAULT_FINISHED_AT,
    DEFAULT_STARTED_AT,
    expected_canonical,
    make_settled_record,
    make_stress_template,
)


class StorageScaleAndConcurrencyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path: Path = Path(self._tmp.name)

    def test_10000_game_cap_boundaries_cascade_and_query_performance(self) -> None:
        db_path: Path = self.tmp_path / "stress-10000.sqlite3"
        # 代表性记录：2 回合真实形状（完整配置/条件/估价/举报/动作/快照/provenance），
        # 每局 209 行（最小模板仅 44 行）；仍用 replace 改 id/时间保持构造可控。
        template: GameRecord = make_settled_record(
            game_id="stress-00000", run_id="run-stress", game_index=1
        )
        total_saves: int = 10005
        retained: int = 10000
        timings: dict[str, float] = {}

        store: SqliteGameStore = SqliteGameStore(db_path)
        try:
            start_all: float = time.perf_counter()
            for index in range(total_saves):
                record: GameRecord = replace(
                    template,
                    game_id=f"stress-{index:05d}",
                    game_index=index + 1,
                    started_at=DEFAULT_STARTED_AT + timedelta(seconds=index),
                    finished_at=DEFAULT_FINISHED_AT + timedelta(seconds=index),
                )
                result: SaveResult = store.save_game(record)
                self.assertTrue(result.ok, f"index={index}: {result.error}")
                if index == 9998:  # 已写 9999 局：未超限，不淘汰
                    self.assertEqual(store.count_games(), 9999)
                elif index == 9999:  # 恰好 10000 局：最早一局仍在
                    self.assertEqual(store.count_games(), 10000)
                    self.assertIsNotNone(store.get_game("stress-00000"))
                elif index == 10000:  # 第 10001 局：只淘汰最旧一局
                    self.assertEqual(store.count_games(), 10000)
                    self.assertIsNone(store.get_game("stress-00000"))
            timings["insert_10005_games"] = time.perf_counter() - start_all

            self.assertEqual(store.count_games(), retained)
            self.assertIsNone(store.get_game("stress-00004"))
            self.assertIsNotNone(store.get_game("stress-00005"))
            self.assertIsNotNone(store.get_game("stress-10004"))

            start_query: float = time.perf_counter()
            page = store.list_games(limit=50, offset=0)
            timings["list_first_page"] = time.perf_counter() - start_query
            self.assertEqual(page.total, 10000)
            self.assertEqual(len(page.items), 50)
            self.assertEqual(page.items[0].game_id, "stress-10004")
            self.assertEqual(page.items[-1].game_id, "stress-09955")

            cutoff = DEFAULT_FINISHED_AT + timedelta(seconds=10000)
            filter_query = GameFilter(
                finished_from=cutoff,
                outcome=HistoryOutcome.OTHER_WON,
                venue=page.items[0].venue,
                deal_price=IntRange.between(1_000_000, 1_000_000),
                profit_loss=IntRange.at_least(80_000),
            )
            start_filter: float = time.perf_counter()
            filtered = store.list_games(filter_query, limit=50)
            timings["filtered_list"] = time.perf_counter() - start_filter
            self.assertEqual(filtered.total, 5)
            self.assertEqual(
                [item.game_id for item in filtered.items],
                [
                    "stress-10004",
                    "stress-10003",
                    "stress-10002",
                    "stress-10001",
                    "stress-10000",
                ],
            )

            expected_latest: GameRecord = replace(
                template,
                game_id="stress-10004",
                game_index=10005,
                started_at=DEFAULT_STARTED_AT + timedelta(seconds=10004),
                finished_at=DEFAULT_FINISHED_AT + timedelta(seconds=10004),
            )
            start_get: float = time.perf_counter()
            loaded: GameRecord | None = store.get_game("stress-10004")
            timings["get_detail"] = time.perf_counter() - start_get
            self.assertEqual(loaded, expected_canonical(expected_latest))

            start_occ: float = time.perf_counter()
            occurrences = store.item_occurrences()
            timings["item_occurrences"] = time.perf_counter() - start_occ
            self.assertEqual(
                [
                    (item.item_id, item.occurrence_count, item.game_count)
                    for item in occurrences
                ],
                [(11, 10000, 10000), (21, 10000, 10000), (31, 10000, 10000)],
            )
        finally:
            store.close()

        # 关闭后核对真实文件：完整性、外键、被淘汰局子表全清、保留局数据仍在。
        raw: sqlite3.Connection = sqlite3.connect(str(db_path))
        try:
            raw.row_factory = sqlite3.Row
            self.assertEqual(
                [tuple(row) for row in raw.execute("PRAGMA integrity_check").fetchall()],
                [("ok",)],
            )
            self.assertEqual(raw.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(
                int(raw.execute("SELECT COUNT(*) FROM games").fetchone()[0]), 10000
            )
            for index in range(5):
                evicted: str = f"stress-{index:05d}"
                for table in CHILD_TABLES:
                    count: int = int(
                        raw.execute(
                            f"SELECT COUNT(*) FROM {table} WHERE game_id = ?",
                            (evicted,),
                        ).fetchone()[0]
                    )
                    self.assertEqual(count, 0, f"{evicted} {table}")
            for kept in ("stress-00005", "stress-10004"):
                for table in CHILD_TABLES:
                    count = int(
                        raw.execute(
                            f"SELECT COUNT(*) FROM {table} WHERE game_id = ?",
                            (kept,),
                        ).fetchone()[0]
                    )
                    self.assertGreater(count, 0, f"{kept} {table}")
        finally:
            raw.close()

        # 性能预算按单机 1 万局实测峰值设置留出较大余量，防止慢机偶发抖动。
        self.assertLess(timings["insert_10005_games"], 90.0, timings)
        self.assertLess(timings["list_first_page"], 2.0, timings)
        self.assertLess(timings["filtered_list"], 2.0, timings)
        self.assertLess(timings["get_detail"], 1.0, timings)
        self.assertLess(timings["item_occurrences"], 2.0, timings)

    def test_concurrent_writers_and_reader_get_snapshot_consistent_pages(self) -> None:
        db_path: Path = self.tmp_path / "concurrent.sqlite3"
        template: GameRecord = make_stress_template()
        errors: list[BaseException] = []
        stop_event: threading.Event = threading.Event()
        store: SqliteGameStore = SqliteGameStore(db_path)
        self.addCleanup(store.close)

        def reader_loop() -> None:
            try:
                while not stop_event.is_set():
                    page = store.list_games(limit=50)
                    if len(page.items) != min(page.total, 50):
                        raise AssertionError(
                            f"total/page 不一致：total={page.total} "
                            f"items={len(page.items)}"
                        )
                    ids: list[str] = [item.game_id for item in page.items]
                    if len(set(ids)) != len(ids):
                        raise AssertionError(f"同一页出现重复 game_id：{ids}")
                    time.sleep(0.0005)
            except BaseException as exc:  # 记录后由主线程断言
                errors.append(exc)
                stop_event.set()

        def save_one(index: int) -> SaveResult:
            record: GameRecord = replace(
                template,
                game_id=f"thread-{index:03d}",
                game_index=index + 1,
                started_at=DEFAULT_STARTED_AT + timedelta(seconds=index),
                finished_at=DEFAULT_FINISHED_AT + timedelta(seconds=index),
            )
            return store.save_game(record)

        reader: threading.Thread = threading.Thread(
            target=reader_loop, name="storage-reader", daemon=True
        )
        reader.start()
        try:
            with ThreadPoolExecutor(max_workers=4) as executor:
                results: list[SaveResult] = list(executor.map(save_one, range(80)))
        finally:
            stop_event.set()
            reader.join(timeout=10.0)
        self.assertFalse(reader.is_alive(), "读线程未退出")
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 80)
        for index, result in enumerate(results):
            self.assertTrue(result.ok, f"index={index}: {result.error}")

        self.assertEqual(store.count_games(), 80)
        all_page = store.list_games(limit=200)
        self.assertEqual(all_page.total, 80)
        self.assertEqual(len(all_page.items), 80)
        self.assertEqual(len({item.game_id for item in all_page.items}), 80)
        self.assertEqual(all_page.items[0].game_id, "thread-079")
        self.assertEqual(all_page.items[-1].game_id, "thread-000")
        expected: GameRecord = replace(
            template,
            game_id="thread-040",
            game_index=41,
            started_at=DEFAULT_STARTED_AT + timedelta(seconds=40),
            finished_at=DEFAULT_FINISHED_AT + timedelta(seconds=40),
        )
        self.assertEqual(store.get_game("thread-040"), expected)

        raw: sqlite3.Connection = sqlite3.connect(str(db_path))
        self.addCleanup(raw.close)
        self.assertEqual(
            [tuple(row) for row in raw.execute("PRAGMA integrity_check").fetchall()],
            [("ok",)],
        )
        self.assertEqual(raw.execute("PRAGMA foreign_key_check").fetchall(), [])


if __name__ == "__main__":
    unittest.main()
