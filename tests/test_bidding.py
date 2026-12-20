"""出价模型公共层测试：共享契约、通用预算规则/视图与价值视图。"""

from __future__ import annotations

import inspect
import unittest
from dataclasses import FrozenInstanceError, replace
from decimal import Decimal

from nte_auction.models.bidding import (
    AssistantRole,
    BiddingIntent,
    BiddingModel,
    BiddingModelInput,
    BiddingModelOutput,
    BudgetRule,
    BudgetView,
    ModelSnapshot,
    Player,
    ValueView,
    compute_budget,
    compute_special_adjust,
)
from nte_auction.models.contracts import (
    MAX_ROUND,
    MIN_ROUND,
    ROUND_FACTORS,
    FieldBuff as SharedFieldBuff,
)
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.valuation.contracts import (
    MAX_ROUND as VALUATION_MAX_ROUND,
    EstimationModelInput,
    Reliability,
    ValueDistribution,
)
from tests.bidding_test_helpers import _dark_input, _hist, _normal_input


class SharedContractTest(unittest.TestCase):
    def test_shared_field_buff_and_round_six(self) -> None:
        from nte_auction.models.valuation.contracts import FieldBuff as ValuationFieldBuff

        self.assertIs(ValuationFieldBuff, SharedFieldBuff)
        self.assertEqual((MIN_ROUND, MAX_ROUND), (1, 6))
        self.assertEqual(VALUATION_MAX_ROUND, 6)
        self.assertEqual(ROUND_FACTORS, (2.0, 1.6, 1.3, 1.1, 1.0, 1.0))
        for round_no in range(1, 7):
            model_input: EstimationModelInput = EstimationModelInput(
                grid=[], round=round_no
            )
            self.assertEqual(model_input.round, round_no)
        with self.assertRaises(ValueError):
            EstimationModelInput(grid=[], round=7)


class BiddingContractTest(unittest.TestCase):
    def test_enums(self) -> None:
        self.assertEqual(len(AssistantRole), 10)
        self.assertEqual(AssistantRole.UNKNOWN.value, "未知")
        self.assertEqual(
            {intent.value for intent in BiddingIntent},
            {"win", "stick", "decoy", "wait", "estimate_ratio", "fallback"},
        )

    def test_player_is_frozen_and_history_validation(self) -> None:
        player: Player = Player(
            name="甲",
            assistant=AssistantRole.ADLER,
            is_myself=True,
            has_exited=False,
            bidding_history=_hist(100_000),
            instrument_history=_hist(),
        )
        self.assertEqual(player.bidding_history[0], 100_000)
        with self.assertRaises(FrozenInstanceError):
            player.name = "乙"
        with self.assertRaises(ValueError):
            Player(
                name="甲",
                assistant=AssistantRole.ADLER,
                is_myself=True,
                has_exited=False,
                bidding_history=(1, 2, 3, 4, 5),
                instrument_history=_hist(),
            )
        with self.assertRaises(ValueError):
            Player(
                name="甲",
                assistant=AssistantRole.ADLER,
                is_myself=True,
                has_exited=False,
                bidding_history=_hist(-1),
                instrument_history=_hist(),
            )
        with self.assertRaises(ValueError):
            Player(
                name="甲",
                assistant=AssistantRole.ADLER,
                is_myself=True,
                has_exited=False,
                bidding_history=(1, 0, 0, 0, 0, True),
                instrument_history=_hist(),
            )
        with self.assertRaises(ValueError):
            Player(
                name="甲",
                assistant="阿德勒",
                is_myself=True,
                has_exited=False,
                bidding_history=_hist(),
                instrument_history=_hist(),
            )

    def test_input_validation(self) -> None:
        valid: BiddingModelInput = _normal_input(
            1,
            2.0,
            my_bid_history=_hist(),
            opponent_bid_histories=(_hist(), _hist(), _hist()),
        )
        self.assertEqual(valid.round, 1)
        self.assertEqual(valid.players[0].bidding_history, (0, 0, 0, 0, 0, 0))
        self.assertIsInstance(valid.budget_rule, BudgetRule)

        for wrong_round in (0, 7):
            with self.assertRaises(ValueError):
                replace(valid, round=wrong_round)
        for wrong_factor in (2, float("nan"), float("inf"), 0.0, -1.0):
            with self.assertRaises(ValueError):
                replace(valid, factor=wrong_factor)
        with self.assertRaises(ValueError):
            replace(valid, system_estimate=-1)
        with self.assertRaises(ValueError):
            replace(valid, grid_total_estimate=-1)
        with self.assertRaises(ValueError):
            replace(valid, known_value=-1)
        with self.assertRaises(ValueError):
            replace(valid, unknown_expected_value=-1)
        with self.assertRaises(ValueError):
            replace(valid, reliability="ok")
        with self.assertRaises(ValueError):
            replace(valid, buff="天黑了")
        with self.assertRaises(ValueError):
            replace(valid, high_value_item_ids=(0,))
        with self.assertRaises(ValueError):
            replace(valid, high_value_item_ids=(1, -2))
        with self.assertRaises(ValueError):
            replace(valid, budget_rule="not-a-rule")
        with self.assertRaises(ValueError):
            replace(valid, players=valid.players[:3])
        all_myself: tuple[Player, ...] = tuple(
            replace(player, is_myself=True) for player in valid.players
        )
        with self.assertRaises(ValueError):
            replace(valid, players=all_myself)
        none_myself: tuple[Player, ...] = tuple(
            replace(player, is_myself=False) for player in valid.players
        )
        with self.assertRaises(ValueError):
            replace(valid, players=none_myself)

        round2: BiddingModelInput = _normal_input(
            2,
            1.6,
            my_bid_history=_hist(100_000),
            opponent_bid_histories=(_hist(200_000), _hist(150_000), _hist(120_000)),
        )
        with self.assertRaises(ValueError):
            replace(round2, own_bidding_history=_hist(100_000, 1))
        with self.assertRaises(ValueError):
            replace(round2, own_bidding_history=_hist(100_000)[:5])
        bad_player: Player = replace(
            round2.players[1], bidding_history=_hist(200_000, 5)
        )
        with self.assertRaises(ValueError):
            replace(round2, players=(round2.players[0], bad_player, round2.players[2], round2.players[3]))
        bad_instrument: Player = replace(
            round2.players[1], instrument_history=_hist(0, 123)
        )
        with self.assertRaises(ValueError):
            replace(round2, players=(round2.players[0], bad_instrument, round2.players[2], round2.players[3]))

        dark: BiddingModelInput = _dark_input(2, 1.6)
        bad_rank: Player = replace(dark.players[0], bidding_history=_hist(5))
        with self.assertRaises(ValueError):
            replace(dark, players=(bad_rank, dark.players[1], dark.players[2], dark.players[3]))

    def test_output_validation_and_defaults(self) -> None:
        output: BiddingModelOutput = BiddingModelOutput(
            bid_decision=1, suggest_exit=False
        )
        self.assertIs(output.intent, BiddingIntent.WAIT)
        self.assertEqual(output.reason, "")
        self.assertEqual(output.bid_decision, 1)
        with self.assertRaises(ValueError):
            BiddingModelOutput(bid_decision=0, suggest_exit=False)
        with self.assertRaises(ValueError):
            BiddingModelOutput(bid_decision=-1, suggest_exit=False)
        with self.assertRaises(ValueError):
            BiddingModelOutput(bid_decision=True, suggest_exit=False)
        with self.assertRaises(ValueError):
            BiddingModelOutput(bid_decision=1, suggest_exit=1)
        with self.assertRaises(ValueError):
            BiddingModelOutput(bid_decision=1, suggest_exit=False, intent="win")
        with self.assertRaises(FrozenInstanceError):
            output.bid_decision = 2


class BiddingModelAbstractionTest(unittest.TestCase):
    def test_config_snapshot_is_abstract(self) -> None:
        class ForwardOnlyBiddingModel(BiddingModel):
            def forward(self, model_input: BiddingModelInput) -> BiddingModelOutput:
                return BiddingModelOutput(bid_decision=1, suggest_exit=False)

        with self.assertRaises(TypeError):
            ForwardOnlyBiddingModel()
        self.assertTrue(inspect.isabstract(ForwardOnlyBiddingModel))
        self.assertEqual(
            BiddingModel.__abstractmethods__,
            frozenset({"forward", "config_snapshot"}),
        )
        self.assertFalse(hasattr(BiddingModel, "config_apply"))
        self.assertFalse(hasattr(BiddingModel, "config_list"))

    def test_subclass_with_forward_and_config_snapshot_instantiates(self) -> None:
        class SnapshotBiddingModel(BiddingModel):
            def forward(self, model_input: BiddingModelInput) -> BiddingModelOutput:
                return BiddingModelOutput(bid_decision=1, suggest_exit=False)

            def config_snapshot(self) -> ModelSnapshot:
                return ModelSnapshot(
                    model_id="stub_model",
                    config_name="",
                    parameters=(),
                )

        self.assertFalse(inspect.isabstract(SnapshotBiddingModel))
        model: SnapshotBiddingModel = SnapshotBiddingModel()
        snapshot: ModelSnapshot = model.config_snapshot()
        self.assertEqual(snapshot.model_id, "stub_model")
        self.assertEqual(snapshot.parameters, ())
        self.assertFalse(hasattr(model, "config_apply"))
        self.assertFalse(hasattr(model, "config_list"))
        model_input: BiddingModelInput = _normal_input(
            1,
            2.0,
            my_bid_history=_hist(),
            opponent_bid_histories=(_hist(), _hist(), _hist()),
        )
        output: BiddingModelOutput = model.forward(model_input)
        self.assertEqual(output.bid_decision, 1)
        self.assertIs(output.intent, BiddingIntent.WAIT)


class BudgetAndValueViewTest(unittest.TestCase):
    def test_budget_formula_and_special_accumulation(self) -> None:
        ratio_rule: BudgetRule = BudgetRule(budget_ratio=0.2)
        ratio_budget: BudgetView = compute_budget(2_000_000, (), ratio_rule)
        self.assertEqual(ratio_budget.adjusted_warehouse_value, 2_400_000)
        self.assertEqual(ratio_budget.bid_cap, 2_400_000)
        self.assertEqual(ratio_budget.special_adjust, 0)

        offset_rule: BudgetRule = BudgetRule(budget_offset=400_000)
        self.assertEqual(
            compute_budget(2_000_000, (), offset_rule).adjusted_warehouse_value,
            2_400_000,
        )

        adjustments: dict[int, int] = {1: 100_000, 2: 30_001}
        special_rule: BudgetRule = BudgetRule(
            budget_ratio=0.1,
            budget_offset=50_000,
            special_item_budget_adjustments=adjustments,
        )
        self.assertEqual(compute_special_adjust((1, 2, 1), adjustments), 230_001)
        self.assertEqual(compute_special_adjust((999, 1), adjustments), 100_000)
        budget: BudgetView = compute_budget(
            2_000_000, (1, 2, 1), special_rule
        )
        self.assertEqual(budget.special_adjust, 230_001)
        self.assertEqual(budget.adjusted_warehouse_value, 2_480_001)

        # 构造时复制配置；外部修改原字典不影响已构造设置。
        adjustments[1] = 999_999
        self.assertEqual(
            compute_special_adjust((1,), special_rule.special_item_budget_adjustments),
            100_000,
        )

        # 浮点比例用 Decimal(str(...)) 精确向下取整；最小为 1。
        floor_budget: BudgetView = compute_budget(
            101, (), BudgetRule(budget_ratio=0.1)
        )
        self.assertEqual(floor_budget.adjusted_warehouse_value, 111)
        zero_budget: BudgetView = compute_budget(0, (), BudgetRule())
        self.assertEqual(zero_budget.adjusted_warehouse_value, 1)

    def test_budget_rule_validation(self) -> None:
        with self.assertRaises(ValueError):
            BudgetRule(budget_ratio=float("nan"))
        with self.assertRaises(ValueError):
            BudgetRule(budget_ratio=1)
        with self.assertRaises(ValueError):
            BudgetRule(budget_offset=True)
        with self.assertRaises(ValueError):
            BudgetRule(special_item_budget_adjustments={0: 100})
        with self.assertRaises(ValueError):
            BudgetRule(special_item_budget_adjustments={1: True})
        with self.assertRaises(ValueError):
            BudgetRule(special_item_budget_adjustments={1: 1.5})
        with self.assertRaises(FrozenInstanceError):
            BudgetRule().budget_offset = 1

    def test_value_view_potential_and_loss_probability(self) -> None:
        distribution: ValueDistribution = ValueDistribution(
            mean=400, p10=100, p25=200, p50=400, p75=800, p90=1600
        )
        view: ValueView = ValueView(distribution)
        self.assertEqual(view.mean, 400)
        self.assertEqual(view.potential_price, 1600)
        self.assertEqual(view.loss_probability(0), Decimal(0))
        self.assertEqual(view.loss_probability(50), Decimal("0.05"))
        self.assertEqual(view.loss_probability(400), Decimal("0.5"))
        self.assertEqual(view.loss_probability(1600), Decimal("0.90"))
        self.assertEqual(view.loss_probability(2000), Decimal("0.95"))
        self.assertEqual(view.loss_probability(2400), Decimal(1))
        self.assertEqual(view.loss_probability(5000), Decimal(1))

        degenerate: ValueView = ValueView(
            ValueDistribution(
                mean=100, p10=100, p25=100, p50=100, p75=100, p90=100
            )
        )
        self.assertEqual(degenerate.loss_probability(100), Decimal(0))
        self.assertEqual(degenerate.loss_probability(101), Decimal(1))


if __name__ == "__main__":
    unittest.main()
