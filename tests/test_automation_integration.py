"""端到端契约冒烟：P2 中枢 + 真实 single_cell_average / simple_linear 模型。"""

from __future__ import annotations

import tempfile
import unittest

from nte_auction.automation.engine import AutomationEngine
from nte_auction.automation.stop import StopToken
from nte_auction.domain.config import RunRequest
from nte_auction.domain.enums import RunEndReason, RunStatus
from nte_auction.models.bidding import BiddingModelInput, BiddingModelOutput
from nte_auction.models.bidding.simple_linear import SimpleLinearBiddingModel
from nte_auction.models.valuation.contracts import (
    EstimationModelInput,
    EstimationModelOutput,
)
from nte_auction.models.valuation.single_cell_average import SingleCellAverageModel

from tests.automation_test_helpers import (
    FakeAuctionWorld,
    make_config,
    make_ledger,
)


class _RealValuationPort:
    _model: SingleCellAverageModel

    def __init__(self) -> None:
        self._model = SingleCellAverageModel()

    def estimate(self, model_input: EstimationModelInput) -> EstimationModelOutput:
        return self._model.forward(model_input)


class _RealBiddingPort:
    _model: SimpleLinearBiddingModel

    def __init__(self) -> None:
        self._model = SimpleLinearBiddingModel()

    def bid(self, model_input: BiddingModelInput) -> BiddingModelOutput:
        return self._model.forward(model_input)


class RealModelIntegrationTest(unittest.TestCase):
    def test_full_game_runs_through_real_models_and_fake_io(self) -> None:
        config = make_config(max_games=1)
        world = FakeAuctionWorld(config)
        request = RunRequest(run_id="real-model-run", config=config)
        token = StopToken()
        with tempfile.TemporaryDirectory() as tmp:
            ledger = make_ledger(tmp)
            engine = AutomationEngine(
                request,
                eye=world,
                hand=world,
                environment=world,
                valuation=_RealValuationPort(),
                bidding=_RealBiddingPort(),
                store=world,
                ledger=ledger,
                clock=world.clock,
                stop_token=token,
            )
            outcome = engine.run()
        self.assertEqual(outcome.status, RunStatus.COMPLETED)
        self.assertEqual(outcome.reason, RunEndReason.MAX_GAMES_REACHED)
        self.assertEqual(len(world.saved_records), 1)
        self.assertEqual(world.hand_calls.count("submit_bid"), 1)
        plan = world.saved_records[0].rounds[0].final_bid_plan
        self.assertIsNotNone(plan)
        assert plan is not None
        self.assertTrue(plan.allowed)
        self.assertGreaterEqual(plan.final_bid, 1)
        self.assertLessEqual(plan.final_bid, plan.assets)
        self.assertEqual(plan.final_bid, min(plan.original_bid, plan.assets))


if __name__ == "__main__":
    unittest.main()
