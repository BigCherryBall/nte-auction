"""P5 与 P2 中枢的真实集成：AutomationEngine 生成的 GameRecord 直接写入 SQLite。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from nte_auction.automation.engine import AutomationEngine
from nte_auction.automation.stop import StopToken
from nte_auction.domain.config import RunConfig, RunRequest
from nte_auction.domain.enums import RunEndReason, RunStatus
from nte_auction.domain.observations import SaveResult
from nte_auction.domain.records import GameRecord
from nte_auction.storage import SqliteGameStore

from tests.automation_test_helpers import (
    FakeAuctionWorld,
    make_config,
    make_ledger,
)
from tests.storage_test_helpers import expected_canonical


class _StorageBackedWorld(FakeAuctionWorld):
    """保留 P2 假眼睛/手/模型，只把 ``GamePort.save_game`` 接到真实历史库。"""

    _store: SqliteGameStore
    stored_records: list[GameRecord]

    def __init__(self, config: RunConfig, store: SqliteGameStore) -> None:
        super().__init__(config)
        self._store = store
        self.stored_records = []

    def save_game(self, record: GameRecord) -> SaveResult:
        result: SaveResult = self._store.save_game(record)
        if result.ok:
            self.stored_records.append(record)
        return result


class EngineStorageIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path: Path = Path(self._tmp.name)

    def test_engine_generated_game_record_is_saved_and_reloaded(self) -> None:
        config: RunConfig = make_config(max_games=1)
        store: SqliteGameStore = SqliteGameStore(self.tmp_path / "integration.sqlite3")
        self.addCleanup(store.close)
        world: _StorageBackedWorld = _StorageBackedWorld(config, store)
        token: StopToken = StopToken()
        engine: AutomationEngine = AutomationEngine(
            RunRequest(run_id="p5-integration-run", config=config),
            eye=world,
            hand=world,
            environment=world,
            valuation=world,
            bidding=world,
            store=world,
            ledger=make_ledger(self._tmp.name),
            clock=world.clock,
            stop_token=token,
        )
        outcome = engine.run()

        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(outcome.reason, RunEndReason.MAX_GAMES_REACHED)
        self.assertEqual(len(world.stored_records), 1)
        record: GameRecord = world.stored_records[0]
        self.assertIsNone(record.config.provenance)
        self.assertEqual(store.count_games(), 1)
        loaded: GameRecord | None = store.get_game(record.game_id)
        self.assertEqual(loaded, expected_canonical(record))
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(len(loaded.rounds), 1)
        self.assertEqual(loaded.rounds[0].outcome.value, "bid_confirmed")
        page = store.list_games()
        self.assertEqual(page.total, 1)
        self.assertEqual(page.items[0].game_id, record.game_id)
        self.assertEqual(page.items[0].round_count, 1)
        self.assertEqual(world.hand_calls.count("submit_bid"), 1)

if __name__ == "__main__":
    unittest.main()
