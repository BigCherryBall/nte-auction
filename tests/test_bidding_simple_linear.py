"""simple_linear 出价模型测试：对手场景、候选/选择、退出建议、兜底与 trace。"""

from __future__ import annotations

import unittest
from dataclasses import FrozenInstanceError, fields, replace
from decimal import Decimal

from nte_auction.common.debug import DebugTrace, TraceEvent, TraceLevel, trace_scope
from nte_auction.models.base import ForwardModel
from nte_auction.models.bidding import (
    AssistantRole,
    BiddingIntent,
    BiddingModel,
    BiddingModelInput,
    BiddingModelOutput,
    BudgetRule,
    BudgetView,
    ModelParameter,
    ModelSnapshot,
    ParameterKind,
    Player,
    ValueView,
    compute_budget,
)
from nte_auction.models.bidding.simple_linear import (
    BidCandidate,
    BidScenario,
    BiddingContext,
    CandidateEvaluation,
    CandidateSet,
    CandidateSource,
    ExitAssessment,
    MODEL_NAME,
    OpponentForecast,
    OpponentForecaster,
    SelectionResult,
    SimpleLinearBiddingModel,
    SimpleLinearSettings,
    StickOpportunity,
    build_candidates,
    build_context,
    compute_dark_bid,
    compute_win_probability,
    evaluate_candidates,
    evaluate_exit,
    fallback_bid,
    find_stick_opportunity,
    select_bid,
)
from nte_auction.models.contracts import MAX_ROUND, ROUND_FACTORS, FieldBuff
from nte_auction.models.valuation.contracts import Reliability, ValueDistribution

from tests.bidding_test_helpers import (
    _FixedForecaster,
    _RaisingForecaster,
    _context_budget,
    _dark_input,
    _dist,
    _hist,
    _normal_input,
    _rank_history,
)


class OpponentForecastTest(unittest.TestCase):
    def test_r1_opening_prior(self) -> None:
        model_input: BiddingModelInput = _normal_input(
            1,
            2.0,
            my_bid_history=_hist(),
            opponent_bid_histories=(_hist(), _hist(), _hist()),
        )
        context, budget = _context_budget(model_input)
        forecast: OpponentForecast = OpponentForecaster(SimpleLinearSettings()).forecast(
            context, budget
        )
        self.assertEqual(forecast.source, "opening_r1")
        self.assertEqual(
            [(scenario.h, scenario.probability) for scenario in forecast.scenarios],
            [
                (400_000, Decimal("0.30")),
                (600_000, Decimal("0.45")),
                (900_000, Decimal("0.25")),
            ],
        )
        self.assertEqual(
            sum(scenario.probability for scenario in forecast.scenarios),
            Decimal(1),
        )

    def test_one_history_default_raise(self) -> None:
        model_input: BiddingModelInput = _normal_input(
            2,
            1.6,
            my_bid_history=_hist(790_000),
            opponent_bid_histories=(_hist(660_000), _hist(500_000), _hist(450_000)),
        )
        context, budget = _context_budget(model_input)
        forecast: OpponentForecast = OpponentForecaster(SimpleLinearSettings()).forecast(
            context, budget
        )
        self.assertEqual(forecast.source, "history")
        self.assertEqual(
            [(scenario.h, scenario.probability) for scenario in forecast.scenarios],
            [
                (660_000, Decimal("0.30")),
                (693_000, Decimal("0.45")),
                (772_200, Decimal("0.25")),
            ],
        )

    def test_adjacent_trend_and_exited_players(self) -> None:
        model_input: BiddingModelInput = _normal_input(
            3,
            1.3,
            my_bid_history=_hist(400_000, 450_000),
            opponent_bid_histories=(
                _hist(300_000, 500_000),
                _hist(),
                _hist(),
            ),
            exited=(False, True, True),
        )
        context, budget = _context_budget(model_input)
        forecast: OpponentForecast = OpponentForecaster(SimpleLinearSettings()).forecast(
            context, budget
        )
        self.assertEqual(
            [(scenario.h, scenario.probability) for scenario in forecast.scenarios],
            [
                (500_000, Decimal("0.30")),
                (700_000, Decimal("0.45")),
                (900_000, Decimal("0.25")),
            ],
        )

        # 没有可用对手历史时退回开局先验。
        no_history: BiddingModelInput = _normal_input(
            2,
            1.6,
            my_bid_history=_hist(100_000),
            opponent_bid_histories=(_hist(), _hist(), _hist()),
            exited=(True, True, True),
        )
        context2, budget2 = _context_budget(no_history)
        forecast2: OpponentForecast = OpponentForecaster(SimpleLinearSettings()).forecast(
            context2, budget2
        )
        self.assertEqual(forecast2.source, "opening_no_history")
        self.assertEqual(
            [scenario.h for scenario in forecast2.scenarios],
            [400_000, 600_000, 900_000],
        )

    def test_roles_and_instruments_do_not_affect_forecast(self) -> None:
        base: BiddingModelInput = _normal_input(
            3,
            1.3,
            my_bid_history=_hist(400_000, 450_000),
            opponent_bid_histories=(
                _hist(300_000, 500_000),
                _hist(280_000, 450_000),
                _hist(260_000, 430_000),
            ),
        )
        changed_players: tuple[Player, ...] = tuple(
            replace(
                player,
                assistant=AssistantRole.HEIYU,
                instrument_history=_hist(3, 2),
            )
            for player in base.players
        )
        changed: BiddingModelInput = replace(base, players=changed_players)
        context_a, budget_a = _context_budget(base)
        context_b, budget_b = _context_budget(changed)
        forecaster: OpponentForecaster = OpponentForecaster(SimpleLinearSettings())
        first: OpponentForecast = forecaster.forecast(context_a, budget_a)
        second: OpponentForecast = forecaster.forecast(context_b, budget_b)
        self.assertEqual(first.scenarios, second.scenarios)
        self.assertEqual(
            sum(scenario.probability for scenario in first.scenarios), Decimal(1)
        )

    def test_dark_rejects_forecast(self) -> None:
        dark_input: BiddingModelInput = _dark_input(2, 1.6)
        context, budget = _context_budget(dark_input)
        with self.assertRaises(ValueError):
            OpponentForecaster(SimpleLinearSettings()).forecast(context, budget)


class CandidatesAndSelectionTest(unittest.TestCase):
    def test_candidates_and_budget_cap(self) -> None:
        model_input: BiddingModelInput = _normal_input(
            2,
            1.6,
            my_bid_history=_hist(790_000),
            opponent_bid_histories=(_hist(660_000), _hist(500_000), _hist(450_000)),
        )
        context, budget = _context_budget(model_input)
        value_view: ValueView = ValueView(model_input.value_distribution)
        forecast: OpponentForecast = OpponentForecaster(SimpleLinearSettings()).forecast(
            context, budget
        )
        candidate_set: CandidateSet = build_candidates(
            context, value_view, budget, forecast.scenarios
        )
        bids: list[int] = [candidate.bid for candidate in candidate_set.candidates]
        self.assertEqual(bids, sorted(set(bids)))
        for expected_bid in (790_000, 1_056_001, 1_108_801, 1_235_521, 2_000_000):
            self.assertIn(expected_bid, bids)
        for candidate in candidate_set.candidates:
            self.assertGreaterEqual(candidate.bid, 1)
            self.assertLessEqual(candidate.bid, budget.bid_cap)
        self.assertFalse(candidate_set.stick.available)
        self.assertEqual(candidate_set.wait_price, 790_000)
        self.assertTrue(candidate_set.wait_from_previous_bid)

        over_cap_scenarios: tuple[BidScenario, ...] = (
            BidScenario(h=1_500_000, probability=Decimal(1)),
        )
        filtered: CandidateSet = build_candidates(
            context, value_view, budget, over_cap_scenarios
        )
        filtered_bids: list[int] = [candidate.bid for candidate in filtered.candidates]
        self.assertNotIn(2_400_001, filtered_bids)
        self.assertIn(budget.bid_cap, filtered_bids)

    def test_q13_threshold_plus_one_and_strict_compare(self) -> None:
        model_input: BiddingModelInput = _normal_input(
            2,
            1.6,
            my_bid_history=_hist(790_000),
            opponent_bid_histories=(_hist(660_000), _hist(500_000), _hist(450_000)),
        )
        context, budget = _context_budget(model_input)
        value_view: ValueView = ValueView(model_input.value_distribution)
        forecast: OpponentForecast = OpponentForecaster(SimpleLinearSettings()).forecast(
            context, budget
        )
        candidate_set: CandidateSet = build_candidates(
            context, value_view, budget, forecast.scenarios
        )
        bids: list[int] = [candidate.bid for candidate in candidate_set.candidates]
        self.assertIn(1_056_001, bids)  # 660000 × 1.6 + 1
        self.assertEqual(
            compute_win_probability(1_056_000, context.factor, forecast.scenarios),
            Decimal(0),
        )
        self.assertEqual(
            compute_win_probability(1_056_001, context.factor, forecast.scenarios),
            Decimal("0.30"),
        )

        # 第二个例子：H=100w × 1.6 + 1 = 1,600,001（161w 缓冲覆盖）。
        million_scenarios: tuple[BidScenario, ...] = (
            BidScenario(h=1_000_000, probability=Decimal(1)),
        )
        million_set: CandidateSet = build_candidates(
            context, value_view, budget, million_scenarios
        )
        million_bids: list[int] = [candidate.bid for candidate in million_set.candidates]
        self.assertIn(1_600_001, million_bids)

        # 浮点系数 1.3 与 h=10：严格大于 13 的最小整数是 14。
        decimal_scenarios: tuple[BidScenario, ...] = (
            BidScenario(h=10, probability=Decimal(1)),
        )
        self.assertEqual(
            compute_win_probability(13, Decimal("1.3"), decimal_scenarios),
            Decimal(0),
        )
        self.assertEqual(
            compute_win_probability(14, Decimal("1.3"), decimal_scenarios),
            Decimal(1),
        )
        simple_input: BiddingModelInput = _normal_input(
            1,
            1.3,
            my_bid_history=_hist(),
            opponent_bid_histories=(_hist(), _hist(), _hist()),
        )
        simple_context, simple_budget = _context_budget(simple_input)
        simple_view: ValueView = ValueView(simple_input.value_distribution)
        simple_set: CandidateSet = build_candidates(
            simple_context, simple_view, simple_budget, decimal_scenarios
        )
        self.assertIn(14, [candidate.bid for candidate in simple_set.candidates])

    def test_selection_max_expected_profit_and_tie_break(self) -> None:
        model_input: BiddingModelInput = _normal_input(
            1,
            2.0,
            my_bid_history=_hist(),
            opponent_bid_histories=(_hist(), _hist(), _hist()),
        )
        context: BiddingContext = build_context(model_input)
        candidate_set: CandidateSet = CandidateSet(
            candidates=(
                BidCandidate(bid=100, sources=(CandidateSource.WIN_THRESHOLD,)),
                BidCandidate(bid=200, sources=(CandidateSource.WIN_THRESHOLD,)),
            ),
            wait_price=1,
            wait_from_previous_bid=False,
            stick=StickOpportunity(available=False),
        )
        def make_eval(bid: int, profit: str) -> CandidateEvaluation:
            return CandidateEvaluation(
                bid=bid,
                sources=(CandidateSource.WIN_THRESHOLD,),
                win_probability=Decimal("0.5"),
                expected_profit=Decimal(profit),
                loss_risk=Decimal("0.4"),
            )

        result: SelectionResult = select_bid(
            candidate_set,
            (make_eval(100, "5"), make_eval(200, "6")),
            context,
        )
        self.assertEqual(result.bid_decision, 200)
        self.assertIs(result.intent, BiddingIntent.WIN)

        tie: SelectionResult = select_bid(
            candidate_set,
            (make_eval(100, "10"), make_eval(200, "10")),
            context,
        )
        self.assertEqual(tie.bid_decision, 100)
        self.assertIs(tie.intent, BiddingIntent.WIN)

    def test_no_positive_ev_stick_and_wait(self) -> None:
        stick_input: BiddingModelInput = _normal_input(
            2,
            1.6,
            my_bid_history=_hist(500_000),
            opponent_bid_histories=(_hist(800_000), _hist(300_000), _hist(200_000)),
            distribution=_dist(1_000_000, 1_500_000),
        )
        stick_output: BiddingModelOutput = SimpleLinearBiddingModel().forward(stick_input)
        self.assertEqual(stick_output.bid_decision, 800_001)
        self.assertIs(stick_output.intent, BiddingIntent.STICK)

        wait_input: BiddingModelInput = _normal_input(
            2,
            1.6,
            my_bid_history=_hist(900_000),
            opponent_bid_histories=(_hist(800_000), _hist(300_000), _hist(200_000)),
            distribution=_dist(1_000_000, 1_500_000),
        )
        wait_output: BiddingModelOutput = SimpleLinearBiddingModel().forward(wait_input)
        self.assertEqual(wait_output.bid_decision, 900_000)
        self.assertIs(wait_output.intent, BiddingIntent.WAIT)

        # 黏人条件的严格边界。
        base_context, base_budget = _context_budget(stick_input)
        base_view: ValueView = ValueView(stick_input.value_distribution)
        opportunity: StickOpportunity = find_stick_opportunity(
            base_context, base_view, base_budget
        )
        self.assertTrue(opportunity.available)
        self.assertEqual(opportunity.price, 800_001)

        high_mean_input: BiddingModelInput = replace(
            stick_input, value_distribution=_dist(1_280_000, 2_000_000)
        )
        high_context, high_budget = _context_budget(high_mean_input)
        self.assertFalse(
            find_stick_opportunity(
                high_context,
                ValueView(high_mean_input.value_distribution),
                high_budget,
            ).available
        )
        low_p90_input: BiddingModelInput = replace(
            stick_input, value_distribution=_dist(1_000_000, 1_280_000)
        )
        low_context, low_budget = _context_budget(low_p90_input)
        self.assertFalse(
            find_stick_opportunity(
                low_context,
                ValueView(low_p90_input.value_distribution),
                low_budget,
            ).available
        )

    def test_natural_low_candidate_is_decoy(self) -> None:
        decoy_input: BiddingModelInput = _normal_input(
            3,
            1.3,
            my_bid_history=_hist(450_000, 500_000),
            opponent_bid_histories=(
                _hist(250_000, 300_000),
                _hist(260_000, 280_000),
                _hist(240_000, 270_000),
            ),
        )
        forecaster: _FixedForecaster = _FixedForecaster(
            (BidScenario(h=300_000, probability=Decimal(1)),)
        )
        output: BiddingModelOutput = SimpleLinearBiddingModel(
            opponent_forecaster=forecaster
        ).forward(decoy_input)
        self.assertEqual(output.bid_decision, 390_001)
        self.assertIs(output.intent, BiddingIntent.DECOY)

    def test_wait_price_clamped_to_bid_cap(self) -> None:
        clamped_input: BiddingModelInput = _normal_input(
            2,
            1.6,
            my_bid_history=_hist(2_500_000),
            opponent_bid_histories=(_hist(100_000), _hist(120_000), _hist(110_000)),
        )
        forecaster: _FixedForecaster = _FixedForecaster(
            (BidScenario(h=5_000_000, probability=Decimal(1)),)
        )
        output: BiddingModelOutput = SimpleLinearBiddingModel(
            opponent_forecaster=forecaster
        ).forward(clamped_input)
        self.assertEqual(output.bid_decision, 2_000_000)
        self.assertIs(output.intent, BiddingIntent.WAIT)
        self.assertIn("超过出价上限", output.reason)


class ExitPolicyTest(unittest.TestCase):
    def test_condition_a(self) -> None:
        distribution: ValueDistribution = _dist(300_000, 900_000)
        base_input: BiddingModelInput = _normal_input(
            2,
            1.6,
            my_bid_history=_hist(100_000),
            opponent_bid_histories=(_hist(850_000), _hist(100_000), _hist(90_000)),
            distribution=distribution,
            grid_total_estimate=80,
            unknown_expected_value=250_000,
        )
        context, _ = _context_budget(base_input)
        assessment: ExitAssessment = evaluate_exit(
            context, ValueView(distribution), SimpleLinearSettings()
        )
        self.assertTrue(assessment.suggest_exit)
        self.assertEqual(assessment.conditions, ("A",))
        output: BiddingModelOutput = SimpleLinearBiddingModel().forward(base_input)
        self.assertTrue(output.suggest_exit)
        self.assertGreaterEqual(output.bid_decision, 1)

        # 总格数必须严格小于 100 且大于 0。
        for grid_total in (0, 100):
            boundary_input: BiddingModelInput = replace(
                base_input, grid_total_estimate=grid_total
            )
            boundary_context, _ = _context_budget(boundary_input)
            self.assertFalse(
                evaluate_exit(
                    boundary_context, ValueView(distribution), SimpleLinearSettings()
                ).suggest_exit
            )

        # mean 必须严格小于 80w。
        mean_boundary_input: BiddingModelInput = replace(
            base_input,
            value_distribution=_dist(800_000, 2_000_000),
            grid_total_estimate=50,
            unknown_expected_value=500_000,
        )
        mean_boundary_context, _ = _context_budget(mean_boundary_input)
        self.assertFalse(
            evaluate_exit(
                mean_boundary_context,
                ValueView(mean_boundary_input.value_distribution),
                SimpleLinearSettings(),
            ).suggest_exit
        )

        # street >= mean + 500_000 的边界。
        at_boundary_input: BiddingModelInput = replace(
            base_input,
            value_distribution=_dist(799_999, 2_000_000),
            grid_total_estimate=80,
            unknown_expected_value=500_000,
            players=(
                base_input.players[0],
                replace(
                    base_input.players[1], bidding_history=_hist(1_299_999)
                ),
                base_input.players[2],
                base_input.players[3],
            ),
        )
        at_boundary_context, _ = _context_budget(at_boundary_input)
        self.assertEqual(
            evaluate_exit(
                at_boundary_context,
                ValueView(at_boundary_input.value_distribution),
                SimpleLinearSettings(),
            ).conditions,
            ("A",),
        )

    def test_condition_b(self) -> None:
        settings: SimpleLinearSettings = SimpleLinearSettings()
        dist_low_unknown: ValueDistribution = _dist(1_000_000, 1_500_000)
        low_unknown_input: BiddingModelInput = _normal_input(
            2,
            1.6,
            my_bid_history=_hist(500_000),
            opponent_bid_histories=(_hist(1_100_000), _hist(200_000), _hist(150_000)),
            distribution=dist_low_unknown,
            grid_total_estimate=200,
            unknown_expected_value=100_000,
        )
        context, _ = _context_budget(low_unknown_input)
        self.assertIn(
            "B",
            evaluate_exit(context, ValueView(dist_low_unknown), settings).conditions,
        )

        # 0.10 × mean 的严格边界：mean=1,000,003 时 100_000 符合，100_001 不符合。
        dist_boundary: ValueDistribution = _dist(1_000_003, 1_500_000)
        boundary_input: BiddingModelInput = replace(
            low_unknown_input,
            value_distribution=dist_boundary,
            unknown_expected_value=100_000,
        )
        boundary_context, _ = _context_budget(boundary_input)
        self.assertIn(
            "B",
            evaluate_exit(boundary_context, ValueView(dist_boundary), settings).conditions,
        )
        just_over_input: BiddingModelInput = replace(
            boundary_input, unknown_expected_value=100_001
        )
        just_over_context, _ = _context_budget(just_over_input)
        self.assertFalse(
            evaluate_exit(
                just_over_context, ValueView(dist_boundary), settings
            ).suggest_exit
        )

        # p90 <= street 分支。
        dist_p90: ValueDistribution = _dist(1_000_000, 1_100_000)
        p90_input: BiddingModelInput = replace(
            low_unknown_input,
            value_distribution=dist_p90,
            unknown_expected_value=500_000,
        )
        p90_context, _ = _context_budget(p90_input)
        self.assertIn(
            "B",
            evaluate_exit(p90_context, ValueView(dist_p90), settings).conditions,
        )

        # street 必须严格大于 mean。
        low_street_input: BiddingModelInput = replace(
            low_unknown_input, unknown_expected_value=0
        )
        low_street_input = replace(
            low_street_input,
            players=(
                low_street_input.players[0],
                replace(
                    low_street_input.players[1], bidding_history=_hist(1_000_000)
                ),
                low_street_input.players[2],
                low_street_input.players[3],
            ),
        )
        low_street_context, _ = _context_budget(low_street_input)
        self.assertFalse(
            evaluate_exit(
                low_street_context, ValueView(dist_low_unknown), settings
            ).suggest_exit
        )

    def test_exit_skipped_for_dark_and_r1_and_does_not_change_bid(self) -> None:
        dark: BiddingModelInput = _dark_input(2, 1.6, mean=300_000)
        dark_context, _ = _context_budget(dark)
        dark_assessment: ExitAssessment = evaluate_exit(
            dark_context, ValueView(dark.value_distribution), SimpleLinearSettings()
        )
        self.assertFalse(dark_assessment.suggest_exit)
        self.assertIn("天黑了", dark_assessment.reason)

        r1: BiddingModelInput = _normal_input(
            1,
            2.0,
            my_bid_history=_hist(),
            opponent_bid_histories=(_hist(), _hist(), _hist()),
            distribution=_dist(300_000, 900_000),
            grid_total_estimate=50,
        )
        r1_context, _ = _context_budget(r1)
        self.assertFalse(
            evaluate_exit(
                r1_context, ValueView(r1.value_distribution), SimpleLinearSettings()
            ).suggest_exit
        )

        base: BiddingModelInput = _normal_input(
            2,
            1.6,
            my_bid_history=_hist(100_000),
            opponent_bid_histories=(_hist(850_000), _hist(100_000), _hist(90_000)),
            distribution=_dist(300_000, 900_000),
            grid_total_estimate=80,
            unknown_expected_value=250_000,
        )
        default_output: BiddingModelOutput = SimpleLinearBiddingModel().forward(base)
        no_exit_model: SimpleLinearBiddingModel = SimpleLinearBiddingModel(
            settings=SimpleLinearSettings(exit_small_grid_max=0, exit_low_mean_max=0)
        )
        no_exit_output: BiddingModelOutput = no_exit_model.forward(base)
        self.assertTrue(default_output.suggest_exit)
        self.assertFalse(no_exit_output.suggest_exit)
        self.assertEqual(default_output.bid_decision, no_exit_output.bid_decision)
        self.assertEqual(default_output.intent, no_exit_output.intent)


class SimpleLinearSettingsTest(unittest.TestCase):
    def test_settings_validation(self) -> None:
        self.assertFalse(hasattr(SimpleLinearSettings(), "budget_rule"))
        with self.assertRaises(ValueError):
            SimpleLinearSettings(exit_unknown_ratio=1.5)
        with self.assertRaises(ValueError):
            SimpleLinearSettings(opening_h_probabilities=(0.3, 0.3, 0.3))
        with self.assertRaises(ValueError):
            SimpleLinearSettings(dark_bid_percentages=(55, 65, 80, 95, 100))
        with self.assertRaises(ValueError):
            SimpleLinearSettings(dark_bid_percentages=(55, 65, 80, 95, 100, 101))
        with self.assertRaises(ValueError):
            SimpleLinearSettings(opening_h_ratios=(0.4, 0.3, 0.5))
        with self.assertRaises(ValueError):
            SimpleLinearSettings(first_raise_ratio=-0.1)
        with self.assertRaises(FrozenInstanceError):
            SimpleLinearSettings().exit_low_mean_max = 1


class ConfigSnapshotTest(unittest.TestCase):
    _EXPECTED_ORDER: tuple[tuple[str, ParameterKind], ...] = (
        ("exit_small_grid_max", ParameterKind.INT),
        ("exit_low_mean_max", ParameterKind.INT),
        ("exit_street_premium", ParameterKind.INT),
        ("exit_unknown_ratio", ParameterKind.FLOAT),
        ("first_raise_ratio", ParameterKind.FLOAT),
        ("high_extra_raise_ratio", ParameterKind.FLOAT),
        ("trend_weight", ParameterKind.FLOAT),
        ("dark_bid_percentages", ParameterKind.INT_TUPLE),
        ("opening_h_ratios", ParameterKind.FLOAT_TUPLE),
        ("opening_h_probabilities", ParameterKind.FLOAT_TUPLE),
        ("opponent_scenario_probabilities", ParameterKind.FLOAT_TUPLE),
    )

    def test_default_snapshot_exact(self) -> None:
        model: SimpleLinearBiddingModel = SimpleLinearBiddingModel()
        snapshot: ModelSnapshot = model.config_snapshot()
        self.assertIsInstance(snapshot, ModelSnapshot)
        self.assertEqual(snapshot.model_id, "simple_linear")
        self.assertEqual(snapshot.model_id, MODEL_NAME)
        self.assertEqual(snapshot.config_name, "")
        self.assertEqual(
            snapshot.parameters,
            (
                ModelParameter.from_int("exit_small_grid_max", 100),
                ModelParameter.from_int("exit_low_mean_max", 800_000),
                ModelParameter.from_int("exit_street_premium", 500_000),
                ModelParameter.from_float("exit_unknown_ratio", 0.10),
                ModelParameter.from_float("first_raise_ratio", 0.05),
                ModelParameter.from_float("high_extra_raise_ratio", 0.12),
                ModelParameter.from_float("trend_weight", 1.0),
                ModelParameter.from_int_tuple(
                    "dark_bid_percentages", (55, 65, 80, 95, 100, 100)
                ),
                ModelParameter.from_float_tuple(
                    "opening_h_ratios", (0.20, 0.30, 0.45)
                ),
                ModelParameter.from_float_tuple(
                    "opening_h_probabilities", (0.30, 0.45, 0.25)
                ),
                ModelParameter.from_float_tuple(
                    "opponent_scenario_probabilities", (0.30, 0.45, 0.25)
                ),
            ),
        )

    def test_default_snapshot_covers_all_eleven_settings_fields(self) -> None:
        snapshot: ModelSnapshot = SimpleLinearBiddingModel().config_snapshot()
        parameters: tuple[ModelParameter, ...] = snapshot.parameters
        self.assertEqual(len(parameters), 11)
        self.assertEqual(
            [(parameter.name, parameter.kind) for parameter in parameters],
            list(self._EXPECTED_ORDER),
        )
        names: list[str] = [parameter.name for parameter in parameters]
        settings_names: set[str] = {
            field.name for field in fields(SimpleLinearSettings)
        }
        self.assertEqual(len(settings_names), 11)
        self.assertEqual(set(names), settings_names)
        self.assertNotIn("budget_rule", names)
        self.assertFalse(any("budget" in name for name in names))
        self.assertEqual(len(names), len(set(names)))

    def test_custom_settings_are_reflected_exactly(self) -> None:
        custom: SimpleLinearSettings = SimpleLinearSettings(
            exit_small_grid_max=0,
            exit_low_mean_max=1,
            exit_street_premium=0,
            exit_unknown_ratio=1.0,
            dark_bid_percentages=(1, 100, 1, 100, 1, 100),
            opening_h_ratios=(0.0, 0.0, 0.0),
            opening_h_probabilities=(0.98, 0.01, 0.01),
            opponent_scenario_probabilities=(0.01, 0.01, 0.98),
            first_raise_ratio=0.0,
            high_extra_raise_ratio=0.0,
            trend_weight=0.0,
        )
        model: SimpleLinearBiddingModel = SimpleLinearBiddingModel(
            settings=custom,
            opponent_forecaster=OpponentForecaster(custom),
        )
        snapshot: ModelSnapshot = model.config_snapshot()
        self.assertEqual(
            snapshot,
            ModelSnapshot(
                model_id="simple_linear",
                config_name="",
                parameters=(
                    ModelParameter.from_int("exit_small_grid_max", 0),
                    ModelParameter.from_int("exit_low_mean_max", 1),
                    ModelParameter.from_int("exit_street_premium", 0),
                    ModelParameter.from_float("exit_unknown_ratio", 1.0),
                    ModelParameter.from_float("first_raise_ratio", 0.0),
                    ModelParameter.from_float("high_extra_raise_ratio", 0.0),
                    ModelParameter.from_float("trend_weight", 0.0),
                    ModelParameter.from_int_tuple(
                        "dark_bid_percentages", (1, 100, 1, 100, 1, 100)
                    ),
                    ModelParameter.from_float_tuple(
                        "opening_h_ratios", (0.0, 0.0, 0.0)
                    ),
                    ModelParameter.from_float_tuple(
                        "opening_h_probabilities", (0.98, 0.01, 0.01)
                    ),
                    ModelParameter.from_float_tuple(
                        "opponent_scenario_probabilities", (0.01, 0.01, 0.98)
                    ),
                ),
            ),
        )
        self.assertNotEqual(
            snapshot, SimpleLinearBiddingModel().config_snapshot()
        )

    def test_repeated_calls_equal_fresh_objects_and_immutable(self) -> None:
        model: SimpleLinearBiddingModel = SimpleLinearBiddingModel()
        model_input: BiddingModelInput = _normal_input(
            2,
            1.6,
            my_bid_history=_hist(790_000),
            opponent_bid_histories=(_hist(660_000), _hist(500_000), _hist(450_000)),
        )
        before: BiddingModelOutput = model.forward(model_input)
        first: ModelSnapshot = model.config_snapshot()
        second: ModelSnapshot = model.config_snapshot()
        after: BiddingModelOutput = model.forward(model_input)
        self.assertEqual(before, after)
        self.assertEqual(first, second)
        self.assertEqual(hash(first), hash(second))
        self.assertIsNot(first, second)
        self.assertIsNot(first.parameters, second.parameters)
        for left, right in zip(first.parameters, second.parameters):
            self.assertEqual(left, right)
            self.assertIsNot(left, right)
        self.assertIsInstance(first.parameters, tuple)
        with self.assertRaises(FrozenInstanceError):
            first.model_id = "other"
        with self.assertRaises(FrozenInstanceError):
            first.config_name = "standard"
        with self.assertRaises(FrozenInstanceError):
            first.parameters = ()
        with self.assertRaises(FrozenInstanceError):
            first.parameters[0].int_value = 1
        with self.assertRaises(FrozenInstanceError):
            first.parameters[7].int_values = (1, 2)
        self.assertEqual(first, model.config_snapshot())


class BiddingModelTest(unittest.TestCase):
    def test_q13_two_examples_default_model(self) -> None:
        example_one: BiddingModelInput = _normal_input(
            2,
            1.6,
            my_bid_history=_hist(790_000),
            opponent_bid_histories=(_hist(660_000), _hist(500_000), _hist(450_000)),
        )
        output_one: BiddingModelOutput = SimpleLinearBiddingModel().forward(example_one)
        self.assertEqual(output_one.bid_decision, 1_235_521)
        self.assertIs(output_one.intent, BiddingIntent.WIN)
        self.assertFalse(output_one.suggest_exit)

        example_two: BiddingModelInput = _normal_input(
            2,
            1.6,
            my_bid_history=_hist(880_000),
            opponent_bid_histories=(_hist(960_000), _hist(600_000), _hist(500_000)),
        )
        output_two: BiddingModelOutput = SimpleLinearBiddingModel().forward(example_two)
        self.assertEqual(output_two.bid_decision, 1_612_801)
        self.assertIs(output_two.intent, BiddingIntent.WIN)

    def test_r1_no_history_and_minimum_one(self) -> None:
        zero_distribution: ValueDistribution = ValueDistribution(
            mean=0, p10=0, p25=0, p50=0, p75=0, p90=0
        )
        input_zero: BiddingModelInput = _normal_input(
            1,
            2.0,
            my_bid_history=_hist(),
            opponent_bid_histories=(_hist(), _hist(), _hist()),
            distribution=zero_distribution,
            grid_total_estimate=0,
            unknown_expected_value=0,
        )
        output_zero: BiddingModelOutput = SimpleLinearBiddingModel().forward(input_zero)
        self.assertEqual(output_zero.bid_decision, 1)
        self.assertIs(output_zero.intent, BiddingIntent.WAIT)
        self.assertIn("R1", output_zero.reason)

        default_r1: BiddingModelInput = _normal_input(
            1,
            2.0,
            my_bid_history=_hist(),
            opponent_bid_histories=(_hist(), _hist(), _hist()),
        )
        default_output: BiddingModelOutput = SimpleLinearBiddingModel().forward(default_r1)
        self.assertGreater(default_output.bid_decision, 1)
        self.assertIs(default_output.intent, BiddingIntent.WIN)

    def test_dark_six_rounds_and_adjusted_base(self) -> None:
        distributions: ValueDistribution = _dist(2_400_001)
        table: list[int] = []
        for round_no, factor in enumerate(ROUND_FACTORS, start=1):
            dark_input: BiddingModelInput = _dark_input(round_no, factor, mean=2_400_001)
            output: BiddingModelOutput = SimpleLinearBiddingModel().forward(dark_input)
            self.assertIs(output.intent, BiddingIntent.ESTIMATE_RATIO)
            self.assertFalse(output.suggest_exit)
            table.append(output.bid_decision)
        self.assertEqual(
            table,
            [1_320_000, 1_560_000, 1_920_000, 2_280_000, 2_400_001, 2_400_001],
        )

        # 预算修正进入暗牌基准；R6 与 R5 比例相同。
        adjusted_input: BiddingModelInput = _dark_input(
            1,
            2.0,
            mean=2_000_000,
            budget_rule=BudgetRule(budget_offset=200_000),
        )
        adjusted_output: BiddingModelOutput = SimpleLinearBiddingModel().forward(
            adjusted_input
        )
        self.assertEqual(adjusted_output.bid_decision, 1_210_000)
        base: int = 2_000_001
        self.assertEqual(compute_dark_bid(base, 5, SimpleLinearSettings()), base)
        self.assertEqual(compute_dark_bid(base, 6, SimpleLinearSettings()), base)
        self.assertEqual(
            compute_dark_bid(1, 1, SimpleLinearSettings()), 1
        )
        self.assertEqual(
            compute_dark_bid(100, 1, SimpleLinearSettings()), 55
        )

        # 天黑了完全不依赖对手名次历史。
        first: BiddingModelInput = _dark_input(
            3, 1.3, mean=2_400_001
        )
        ranks: tuple[tuple[int, ...], ...] = (
            _rank_history(4, 2),
            _rank_history(1, 2),
            _rank_history(3, 2),
            _rank_history(2, 2),
        )
        second: BiddingModelInput = _dark_input(
            3, 1.3, mean=2_400_001, ranks=ranks
        )
        self.assertEqual(
            SimpleLinearBiddingModel().forward(first).bid_decision,
            SimpleLinearBiddingModel().forward(second).bid_decision,
        )

    def test_two_or_three_player_game(self) -> None:
        sparse: BiddingModelInput = _normal_input(
            2,
            1.6,
            my_bid_history=_hist(100_000),
            opponent_bid_histories=(_hist(200_000), _hist(), _hist()),
            exited=(False, True, True),
        )
        context, budget = _context_budget(sparse)
        forecast: OpponentForecast = OpponentForecaster(SimpleLinearSettings()).forecast(
            context, budget
        )
        self.assertEqual(
            [scenario.h for scenario in forecast.scenarios],
            [200_000, 210_000, 234_000],
        )
        sparse_output: BiddingModelOutput = SimpleLinearBiddingModel().forward(sparse)
        self.assertEqual(sparse_output.bid_decision, 374_401)
        self.assertIs(sparse_output.intent, BiddingIntent.WIN)

    def test_r6_factor_one(self) -> None:
        all_five: tuple[int, ...] = (500_000, 500_000, 500_000, 500_000, 500_000)
        opp_one: tuple[int, ...] = (600_000, 600_000, 600_000, 600_000, 600_000)
        opp_two: tuple[int, ...] = (400_000, 400_000, 400_000, 400_000, 400_000)
        opp_three: tuple[int, ...] = (300_000, 300_000, 300_000, 300_000, 300_000)
        r6_input: BiddingModelInput = _normal_input(
            6,
            1.0,
            my_bid_history=_hist(*all_five),
            opponent_bid_histories=(_hist(*opp_one), _hist(*opp_two), _hist(*opp_three)),
        )
        output: BiddingModelOutput = SimpleLinearBiddingModel().forward(r6_input)
        self.assertEqual(output.bid_decision, 672_001)
        self.assertIs(output.intent, BiddingIntent.WIN)
        self.assertGreaterEqual(output.bid_decision, 1)
        tie_scenarios: tuple[BidScenario, ...] = (
            BidScenario(h=600_000, probability=Decimal(1)),
        )
        self.assertEqual(
            compute_win_probability(600_000, Decimal("1"), tie_scenarios),
            Decimal(0),
        )
        self.assertEqual(
            compute_win_probability(600_001, Decimal("1"), tie_scenarios),
            Decimal(1),
        )

    def test_fallback_keeps_previous_bid_or_one(self) -> None:
        previous: BiddingModelInput = _normal_input(
            2,
            1.6,
            my_bid_history=_hist(555_000),
            opponent_bid_histories=(_hist(660_000), _hist(500_000), _hist(450_000)),
        )
        raising_model: SimpleLinearBiddingModel = SimpleLinearBiddingModel(
            opponent_forecaster=_RaisingForecaster()
        )
        with self.assertLogs("nte_auction.models.bidding", level="ERROR"):
            output: BiddingModelOutput = raising_model.forward(previous)
        self.assertEqual(output.bid_decision, 555_000)
        self.assertIs(output.intent, BiddingIntent.FALLBACK)
        self.assertFalse(output.suggest_exit)
        self.assertIn("RuntimeError", output.reason)
        self.assertIn("对手预判失败", output.reason)

        first_round: BiddingModelInput = _normal_input(
            1,
            2.0,
            my_bid_history=_hist(),
            opponent_bid_histories=(_hist(), _hist(), _hist()),
        )
        with self.assertLogs("nte_auction.models.bidding", level="ERROR"):
            output_r1: BiddingModelOutput = raising_model.forward(first_round)
        self.assertEqual(output_r1.bid_decision, 1)
        self.assertIs(output_r1.intent, BiddingIntent.FALLBACK)
        self.assertEqual(fallback_bid(previous), 555_000)
        self.assertEqual(fallback_bid(first_round), 1)

        # 即使异常发生在读取兜底数据本身（绕过构造校验的突变输入），也不向外抛异常。
        mutated: BiddingModelInput = _normal_input(
            2,
            1.6,
            my_bid_history=_hist(555_000),
            opponent_bid_histories=(_hist(660_000), _hist(500_000), _hist(450_000)),
        )
        mutated.round = 99
        with self.assertLogs("nte_auction.models.bidding", level="ERROR"):
            mutated_output: BiddingModelOutput = SimpleLinearBiddingModel().forward(mutated)
        self.assertEqual(mutated_output.bid_decision, 1)
        self.assertIs(mutated_output.intent, BiddingIntent.FALLBACK)

    def test_determinism_trace_and_no_config_interface(self) -> None:
        model_input: BiddingModelInput = _normal_input(
            2,
            1.6,
            my_bid_history=_hist(790_000),
            opponent_bid_histories=(_hist(660_000), _hist(500_000), _hist(450_000)),
        )
        model: SimpleLinearBiddingModel = SimpleLinearBiddingModel()
        self.assertEqual(MODEL_NAME, "simple_linear")
        self.assertIsInstance(model, BiddingModel)
        self.assertIsInstance(model, ForwardModel)
        self.assertFalse(hasattr(model, "config_apply"))
        self.assertFalse(hasattr(model, "config_list"))
        first: BiddingModelOutput = model.forward(model_input)
        again: BiddingModelOutput = model.forward(model_input)
        self.assertEqual(first, again)
        self.assertEqual(first, SimpleLinearBiddingModel().forward(model_input))

        trace: DebugTrace = DebugTrace(name="bidding-test", max_events=500)
        with trace_scope(trace):
            traced: BiddingModelOutput = model.forward(model_input)
        self.assertEqual(traced, first)
        categories: list[str] = [event.category for event in trace.events]
        for category in (
            "bidding.forward.start",
            "bidding.context",
            "bidding.budget",
            "bidding.opponent",
            "bidding.candidates",
            "bidding.select",
            "bidding.exit",
            "bidding.forward.finish",
        ):
            self.assertIn(category, categories)
        budget_event: TraceEvent = next(
            event for event in trace.events if event.category == "bidding.budget"
        )
        budget_data: dict[str, str] = dict(budget_event.data)
        self.assertEqual(budget_data["adjusted_warehouse_value"], "2000000")
        self.assertEqual(budget_data["bid_cap"], "2000000")
        select_event: TraceEvent = next(
            event for event in trace.events if event.category == "bidding.select"
        )
        select_data: dict[str, str] = dict(select_event.data)
        self.assertEqual(select_data["intent"], "win")
        self.assertEqual(select_data["selected_bid"], str(first.bid_decision))
        finish_event: TraceEvent = trace.events[-1]
        self.assertEqual(finish_event.category, "bidding.forward.finish")
        self.assertEqual(finish_event.level, TraceLevel.DEBUG)

        # 异常兜底产生 ERROR trace。
        fallback_trace: DebugTrace = DebugTrace(name="bidding-fallback", max_events=100)
        raising_model: SimpleLinearBiddingModel = SimpleLinearBiddingModel(
            opponent_forecaster=_RaisingForecaster()
        )
        with self.assertLogs("nte_auction.models.bidding", level="ERROR"):
            with trace_scope(fallback_trace):
                fallback_output: BiddingModelOutput = raising_model.forward(model_input)
        self.assertIs(fallback_output.intent, BiddingIntent.FALLBACK)
        fallback_events: list[TraceEvent] = [
            event for event in fallback_trace.events if event.category == "bidding.fallback"
        ]
        self.assertEqual(len(fallback_events), 1)
        self.assertEqual(fallback_events[0].level, TraceLevel.ERROR)
        fallback_data: dict[str, str] = dict(fallback_events[0].data)
        self.assertEqual(fallback_data["fallback_bid"], "790000")


if __name__ == "__main__":
    unittest.main()
