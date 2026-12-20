"""P7 防重复采样：真实眼睛连续读失败时限次中止，不无限滚动三页网格。"""

from __future__ import annotations

import tempfile
import unittest

from nte_auction.automation.engine import AutomationEngine
from nte_auction.domain.enums import RunEndReason, RunStatus
from tests.automation_test_helpers import (
    FakeAuctionWorld,
    make_config,
    make_engine,
    make_ledger,
)


class _RoundReadFailsWorld(FakeAuctionWorld):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.round_read_calls = 0

    def read_round(self):
        self.round_read_calls += 1
        return None


class _SettlementReadFailsWorld(FakeAuctionWorld):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.settlement_read_calls = 0

    def read_settlement(self):
        self.settlement_read_calls += 1
        return None


class P7ReadFailFastTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def _run(self, world: FakeAuctionWorld, ledger):
        engine: AutomationEngine = make_engine(world, ledger)
        return engine.run()

    def test_round_observation_fails_fast_after_two_full_reads(self) -> None:
        config = make_config(max_games=1)
        world = _RoundReadFailsWorld(config)
        ledger = make_ledger(self._tmp.name)
        outcome = self._run(world, ledger)
        self.assertEqual(outcome.status, RunStatus.FAILED)
        self.assertEqual(outcome.reason, RunEndReason.OBSERVATION_TIMEOUT)
        self.assertEqual(world.round_read_calls, 2)
        self.assertEqual(world.saved_records, [])
        self.assertNotIn("submit_bid", world.hand_calls)
        self.assertIn("停止重试", outcome.message)

    def test_settlement_read_fails_fast_after_two_attempts(self) -> None:
        config = make_config(max_games=1)
        world = _SettlementReadFailsWorld(config)
        ledger = make_ledger(self._tmp.name)
        outcome = self._run(world, ledger)
        self.assertEqual(outcome.status, RunStatus.FAILED)
        self.assertEqual(outcome.reason, RunEndReason.OBSERVATION_TIMEOUT)
        self.assertEqual(world.settlement_read_calls, 2)
        self.assertEqual(world.saved_records, [])
        self.assertIn("停止重试", outcome.message)


if __name__ == "__main__":
    unittest.main()
