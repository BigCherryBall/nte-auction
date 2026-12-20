"""P6 界面草稿 → RunConfig / 模型快照 / RunProvenance 显式映射测试。"""

from __future__ import annotations

import unittest
from dataclasses import replace

from nte_auction.app.config_builder import (
    BiddingSettingsDraft,
    BuiltRun,
    ConfigBuildError,
    RunConfigDraft,
    SpecialItemBudget,
    build_bidding_settings,
    build_run_config,
    default_round_policies,
)
from nte_auction.app.model_catalog import BIDDING_MODEL_ID, VALUATION_MODEL_ID
from nte_auction.domain.config import (
    ConditionRule,
    InstrumentPolicy,
    RunConfig,
    TimingConfig,
    conditional_instrument,
    direct_instrument,
    no_instrument,
)
from nte_auction.domain.enums import (
    ConditionCombinator,
    ConditionKind,
    ExitStrategy,
    InstrumentGroup,
    InstrumentId,
    InstrumentPolicyMode,
    Venue,
)
from nte_auction.models.bidding import AssistantRole, BudgetRule
from nte_auction.models.bidding.simple_linear import SimpleLinearSettings
from nte_auction.models.catalog import Quality
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.geometry import GridShape
from nte_auction.models.snapshot import ModelParameter, ModelSnapshot, ParameterKind


def _settings_draft() -> BiddingSettingsDraft:
    return BiddingSettingsDraft(
        exit_small_grid_max=120,
        exit_low_mean_max=850_000,
        exit_street_premium=550_000,
        exit_unknown_ratio=0.2,
        dark_bid_percentages=(50, 60, 70, 80, 90, 95),
        opening_h_ratios=(0.15, 0.25, 0.4),
        opening_h_probabilities=(0.2, 0.5, 0.3),
        opponent_scenario_probabilities=(0.25, 0.5, 0.25),
        first_raise_ratio=0.06,
        high_extra_raise_ratio=0.13,
        trend_weight=1.2,
    )


def _policies() -> tuple[InstrumentPolicy, ...]:
    return (
        conditional_instrument(
            conditions=(
                ConditionRule(
                    kind=ConditionKind.SHAPE_EXISTS,
                    shapes=(GridShape(rows=1, cols=2),),
                ),
                ConditionRule(
                    kind=ConditionKind.QUALITY_EXISTS,
                    qualities=(Quality.GOLD, Quality.RED),
                ),
            ),
            primary_order=(InstrumentId.LARGE_APPRAISAL, InstrumentId.LARGE_SIZE),
            fallback_order=(InstrumentId.TWO_CELL_AVERAGE,),
            combinator=ConditionCombinator.ANY,
        ),
        direct_instrument((InstrumentId.GOLD_TOTAL, InstrumentId.GOLD_CELLS)),
        no_instrument(),
        no_instrument(),
        no_instrument(),
        no_instrument(),
    )


def _draft() -> RunConfigDraft:
    return RunConfigDraft(
        venue=Venue.CORAL,
        assistant=AssistantRole.HANIYA,
        instrument_group=InstrumentGroup.GENERAL_ADVANCED,
        valuation_model_id=VALUATION_MODEL_ID,
        valuation_config="standard",
        bidding_model_id=BIDDING_MODEL_ID,
        budget_ratio_percent=12.5,
        budget_offset=-70_000,
        special_item_budgets=(
            SpecialItemBudget(item_id=4, amount=1_000_000),
            SpecialItemBudget(item_id=1, amount=50_000),
            SpecialItemBudget(item_id=7, amount=0),
        ),
        round_instrument_policies=_policies(),
        exit_strategy=ExitStrategy.THRESHOLD_PER_ROUND,
        round_exit_thresholds=(1_000_000, 900_000, 800_000, 0, 0, 0),
        report_check_enabled=True,
        bidding_settings=_settings_draft(),
    )


def _parameter(snapshot: ModelSnapshot, name: str) -> ModelParameter:
    for parameter in snapshot.parameters:
        if parameter.name == name:
            return parameter
    raise AssertionError(f"缺少参数 {name}")


def _int_param(snapshot: ModelSnapshot, name: str) -> int:
    parameter: ModelParameter = _parameter(snapshot, name)
    if parameter.kind is not ParameterKind.INT:
        raise AssertionError(f"{name} 不是 INT")
    return parameter.int_value


def _float_param(snapshot: ModelSnapshot, name: str) -> float:
    parameter: ModelParameter = _parameter(snapshot, name)
    if parameter.kind is not ParameterKind.FLOAT:
        raise AssertionError(f"{name} 不是 FLOAT")
    return parameter.float_value


def _int_tuple_param(snapshot: ModelSnapshot, name: str) -> tuple[int, ...]:
    parameter: ModelParameter = _parameter(snapshot, name)
    if parameter.kind is not ParameterKind.INT_TUPLE:
        raise AssertionError(f"{name} 不是 INT_TUPLE")
    return parameter.int_values


def _float_tuple_param(snapshot: ModelSnapshot, name: str) -> tuple[float, ...]:
    parameter: ModelParameter = _parameter(snapshot, name)
    if parameter.kind is not ParameterKind.FLOAT_TUPLE:
        raise AssertionError(f"{name} 不是 FLOAT_TUPLE")
    return parameter.float_values


class ConfigBuilderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from nte_auction.app.model_catalog import ModelCatalog

        cls.catalog = ModelCatalog.load_default()

    def _build(self, draft: RunConfigDraft) -> BuiltRun:
        return build_run_config(draft, catalog=self.catalog)

    def _error_fields(self, draft: RunConfigDraft) -> tuple[str, ...]:
        with self.assertRaises(ConfigBuildError) as context:
            self._build(draft)
        error: ConfigBuildError = context.exception
        self.assertTrue(error.errors)
        self.assertTrue(all(item.message for item in error.errors))
        return tuple(item.field for item in error.errors)

    def test_base_draft_maps_every_public_field(self) -> None:
        built = self._build(_draft())
        config: RunConfig = built.config
        self.assertEqual(config.venue, Venue.CORAL)
        self.assertEqual(config.assistant, AssistantRole.HANIYA)
        self.assertEqual(config.instrument_group, InstrumentGroup.GENERAL_ADVANCED)
        self.assertEqual(config.valuation_model_id, "single_cell_average")
        self.assertEqual(config.valuation_config, "standard")
        self.assertEqual(config.bidding_model_id, "simple_linear")
        self.assertEqual(config.budget_rule.budget_ratio, 0.125)
        self.assertEqual(config.budget_rule.budget_offset, -70_000)
        self.assertEqual(
            dict(config.budget_rule.special_item_budget_adjustments),
            {4: 1_000_000, 1: 50_000},
        )
        self.assertEqual(config.round_instrument_policies, _policies())
        self.assertEqual(config.exit_strategy, ExitStrategy.THRESHOLD_PER_ROUND)
        self.assertEqual(
            config.round_exit_thresholds, (1_000_000, 900_000, 800_000, 0, 0, 0)
        )
        self.assertTrue(config.report_check_enabled)
        self.assertEqual(config.max_games, 0)
        self.assertEqual(config.required_min_assets, 0)
        self.assertEqual(config.timing, TimingConfig())
        self.assertIs(config.provenance, built.assembly.provenance)
        self.assertIsInstance(config, RunConfig)

    def test_provenance_matches_actual_models_and_all_11_bidding_params(self) -> None:
        built = self._build(_draft())
        provenance = built.config.provenance
        self.assertIsNotNone(provenance)
        if provenance is None:
            raise AssertionError("built.config.provenance 不应为空")
        self.assertEqual(
            provenance.bidding_model,
            built.assembly.bidding_model.config_snapshot(),
        )
        self.assertEqual(
            provenance.valuation_model,
            built.assembly.valuation_model.config_snapshot(),
        )
        snapshot: ModelSnapshot = provenance.bidding_model
        self.assertEqual(snapshot.model_id, "simple_linear")
        self.assertEqual(snapshot.config_name, "")
        self.assertEqual(len(snapshot.parameters), 11)
        self.assertEqual(_int_param(snapshot, "exit_small_grid_max"), 120)
        self.assertEqual(_int_param(snapshot, "exit_low_mean_max"), 850_000)
        self.assertEqual(_int_param(snapshot, "exit_street_premium"), 550_000)
        self.assertAlmostEqual(
            _float_param(snapshot, "exit_unknown_ratio"), 0.2
        )
        self.assertEqual(
            _int_tuple_param(snapshot, "dark_bid_percentages"),
            (50, 60, 70, 80, 90, 95),
        )
        self.assertEqual(
            _float_tuple_param(snapshot, "opening_h_ratios"),
            (0.15, 0.25, 0.4),
        )
        self.assertEqual(
            _float_tuple_param(snapshot, "opening_h_probabilities"),
            (0.2, 0.5, 0.3),
        )
        self.assertEqual(
            _float_tuple_param(snapshot, "opponent_scenario_probabilities"),
            (0.25, 0.5, 0.25),
        )
        self.assertAlmostEqual(
            _float_param(snapshot, "first_raise_ratio"), 0.06
        )
        self.assertAlmostEqual(
            _float_param(snapshot, "high_extra_raise_ratio"), 0.13
        )
        self.assertAlmostEqual(_float_param(snapshot, "trend_weight"), 1.2)

    def test_budget_ratio_percent_conversion_and_boundaries(self) -> None:
        for percent, expected in (
            (12.5, 0.125),
            (1.5, 0.015),
            (-50.0, -0.5),
            (50.0, 0.5),
            (0.0, 0.0),
            (-0.0, 0.0),
        ):
            with self.subTest(percent=percent):
                draft: RunConfigDraft = replace(
                    _draft(), budget_ratio_percent=percent
                )
                config: RunConfig = self._build(draft).config
                self.assertEqual(config.budget_rule.budget_ratio, expected)
        for offset in (-500_000, 0, 500_000):
            with self.subTest(offset=offset):
                draft = replace(_draft(), budget_offset=offset)
                self.assertEqual(
                    self._build(draft).config.budget_rule.budget_offset, offset
                )

    def test_special_budget_mapping_omits_zero_and_accepts_maximums(self) -> None:
        budgets: tuple[SpecialItemBudget, ...] = (
            SpecialItemBudget(4, 30_000_000),
            SpecialItemBudget(7, 3_000_000),
            SpecialItemBudget(1, 10_000_000),
            SpecialItemBudget(2, 10_000_000),
            SpecialItemBudget(3, 0),
            SpecialItemBudget(5, 10_000_000),
        )
        draft: RunConfigDraft = replace(_draft(), special_item_budgets=budgets)
        config: RunConfig = self._build(draft).config
        adjustments = dict(config.budget_rule.special_item_budget_adjustments)
        self.assertEqual(
            adjustments,
            {
                4: 30_000_000,
                7: 3_000_000,
                1: 10_000_000,
                2: 10_000_000,
                5: 10_000_000,
            },
        )

    def test_invalid_budget_values_are_field_specific(self) -> None:
        for ratio in (50.0001, -50.0001, float("nan"), float("inf")):
            with self.subTest(ratio=ratio):
                fields = self._error_fields(
                    replace(_draft(), budget_ratio_percent=ratio)
                )
                self.assertIn("budget_ratio_percent", fields)
        for offset in (-500_001, 500_001, True):
            with self.subTest(offset=offset):
                fields = self._error_fields(
                    replace(_draft(), budget_offset=offset)
                )
                self.assertIn("budget_offset", fields)

    def test_invalid_special_budgets_are_rejected(self) -> None:
        cases: tuple[tuple[SpecialItemBudget, ...], ...] = (
            (SpecialItemBudget(6, 100),),  # 超级存储盘属于“大红”，不在关注清单
            (SpecialItemBudget(999, 100),),
            (SpecialItemBudget(4, 100), SpecialItemBudget(4, 200)),
            (SpecialItemBudget(4, -1),),
            (SpecialItemBudget(4, 30_000_001),),
            (SpecialItemBudget(7, 3_000_001),),
            (SpecialItemBudget(1, True),),
        )
        for budgets in cases:
            with self.subTest(budgets=budgets):
                fields = self._error_fields(
                    replace(_draft(), special_item_budgets=budgets)
                )
                self.assertIn("special_item_budgets", fields)

    def test_bidding_settings_build_and_from_settings_round_trip(self) -> None:
        settings: SimpleLinearSettings = build_bidding_settings(_settings_draft())
        self.assertIsInstance(settings, SimpleLinearSettings)
        self.assertEqual(
            settings,
            SimpleLinearSettings(
                exit_small_grid_max=120,
                exit_low_mean_max=850_000,
                exit_street_premium=550_000,
                exit_unknown_ratio=0.2,
                dark_bid_percentages=(50, 60, 70, 80, 90, 95),
                opening_h_ratios=(0.15, 0.25, 0.4),
                opening_h_probabilities=(0.2, 0.5, 0.3),
                opponent_scenario_probabilities=(0.25, 0.5, 0.25),
                first_raise_ratio=0.06,
                high_extra_raise_ratio=0.13,
                trend_weight=1.2,
            ),
        )
        draft_again: BiddingSettingsDraft = BiddingSettingsDraft.from_settings(
            settings
        )
        self.assertEqual(draft_again, _settings_draft())

    def test_invalid_bidding_settings_report_specific_fields(self) -> None:
        cases: tuple[tuple[str, BiddingSettingsDraft], ...] = (
            (
                "opening_h_probabilities",
                replace(
                    _settings_draft(),
                    opening_h_probabilities=(0.2, 0.2, 0.2),
                ),
            ),
            (
                "opening_h_probabilities",
                replace(
                    _settings_draft(),
                    opening_h_probabilities=(0.0, 0.5, 0.5),
                ),
            ),
            (
                "opponent_scenario_probabilities",
                replace(
                    _settings_draft(),
                    opponent_scenario_probabilities=(0.5, 0.5, 0.5),
                ),
            ),
            (
                "opening_h_ratios",
                replace(_settings_draft(), opening_h_ratios=(0.3, 0.2, 0.4)),
            ),
            (
                "dark_bid_percentages",
                replace(_settings_draft(), dark_bid_percentages=(0, 60, 70, 80, 90, 95)),
            ),
            (
                "dark_bid_percentages",
                replace(_settings_draft(), dark_bid_percentages=(50, 60, 70, 80, 90)),
            ),
            (
                "dark_bid_percentages",
                replace(_settings_draft(), dark_bid_percentages=(50, 60, 70, 80, 90, 101)),
            ),
            (
                "exit_unknown_ratio",
                replace(_settings_draft(), exit_unknown_ratio=1.1),
            ),
            (
                "exit_unknown_ratio",
                replace(_settings_draft(), exit_unknown_ratio=-0.1),
            ),
            (
                "first_raise_ratio",
                replace(_settings_draft(), first_raise_ratio=-0.01),
            ),
            (
                "trend_weight",
                replace(_settings_draft(), trend_weight=float("inf")),
            ),
            (
                "exit_small_grid_max",
                replace(_settings_draft(), exit_small_grid_max=-1),
            ),
            (
                "exit_low_mean_max",
                replace(_settings_draft(), exit_low_mean_max=True),
            ),
        )
        for expected_field, settings_draft in cases:
            with self.subTest(field=expected_field, values=settings_draft):
                fields = self._error_fields(
                    replace(_draft(), bidding_settings=settings_draft)
                )
                self.assertIn(expected_field, fields)

    def test_invalid_model_and_role_selections_are_field_specific(self) -> None:
        self.assertIn(
            "assistant",
            self._error_fields(replace(_draft(), assistant=AssistantRole.UNKNOWN)),
        )
        self.assertIn(
            "valuation_model_id",
            self._error_fields(replace(_draft(), valuation_model_id="missing")),
        )
        self.assertIn(
            "valuation_model_id",
            self._error_fields(replace(_draft(), valuation_config="missing")),
        )
        self.assertIn(
            "bidding_model_id",
            self._error_fields(replace(_draft(), bidding_model_id="missing")),
        )

    def test_invalid_round_policies_are_field_specific(self) -> None:
        valid: tuple[InstrumentPolicy, ...] = _policies()
        cases: tuple[tuple[str, tuple[InstrumentPolicy, ...]], ...] = (
            ("round_instrument_policies", valid[:5]),
            (
                "round_instrument_policies",
                valid[:5]
                + (
                    direct_instrument((InstrumentId.LARGE_APPRAISAL,)),
                ),
            ),
        )
        for expected_field, policies in cases:
            with self.subTest(field=expected_field, count=len(policies)):
                fields = self._error_fields(
                    replace(_draft(), round_instrument_policies=policies)
                )
                self.assertIn(expected_field, fields)

        group_draft: RunConfigDraft = replace(
            _draft(), instrument_group=InstrumentGroup.APPRAISAL_ADVANCED
        )
        fields = self._error_fields(group_draft)
        self.assertIn("round_instrument_policies", fields)

    def test_invalid_exit_thresholds_are_field_specific(self) -> None:
        for thresholds in (
            (0, 0, 0, 0, 0),
            (0, 0, 0, 0, 0, -1),
            (0, 0, 0, 0, 0, True),
        ):
            with self.subTest(thresholds=thresholds):
                fields = self._error_fields(
                    replace(_draft(), round_exit_thresholds=thresholds)
                )
                self.assertIn("round_exit_thresholds", fields)

    def test_max_games_required_assets_and_version_overrides(self) -> None:
        draft: RunConfigDraft = replace(
            _draft(), max_games=3, required_min_assets=1_000_000
        )
        built = build_run_config(
            draft,
            catalog=self.catalog,
            app_version="9.9.9-p6",
            layout_version="layout-p6",
        )
        self.assertEqual(built.config.max_games, 3)
        self.assertEqual(built.config.required_min_assets, 1_000_000)
        if built.config.provenance is None:
            raise AssertionError("built.config.provenance 不应为空")
        self.assertEqual(built.config.provenance.app_version, "9.9.9-p6")
        self.assertEqual(built.config.provenance.layout_version, "layout-p6")
        self.assertEqual(built.assembly.provenance.app_version, "9.9.9-p6")

        self.assertIn(
            "max_games",
            self._error_fields(replace(_draft(), max_games=-1)),
        )
        self.assertIn(
            "required_min_assets",
            self._error_fields(replace(_draft(), required_min_assets=-1)),
        )

    def test_multiple_errors_are_aggregated(self) -> None:
        draft: RunConfigDraft = replace(
            _draft(),
            budget_ratio_percent=60.0,
            bidding_model_id="missing",
            special_item_budgets=(SpecialItemBudget(6, 1),),
            bidding_settings=replace(
                _settings_draft(), opening_h_probabilities=(0.4, 0.4, 0.4)
            ),
        )
        fields = self._error_fields(draft)
        for expected in (
            "budget_ratio_percent",
            "bidding_model_id",
            "special_item_budgets",
            "opening_h_probabilities",
        ):
            self.assertIn(expected, fields)

    def test_public_budget_never_appears_in_model_private_parameters(self) -> None:
        built = self._build(_draft())
        provenance = built.config.provenance
        if provenance is None:
            raise AssertionError("built.config.provenance 不应为空")
        for snapshot in (provenance.valuation_model, provenance.bidding_model):
            names = {parameter.name for parameter in snapshot.parameters}
            for forbidden in (
                "budget_rule",
                "budget_ratio",
                "budget_offset",
                "special_item_budget_adjustments",
            ):
                self.assertNotIn(forbidden, names)

    def test_build_is_deterministic_and_does_not_mutate_input(self) -> None:
        draft: RunConfigDraft = _draft()
        before: RunConfigDraft = replace(draft)
        first = self._build(draft)
        second = self._build(draft)
        self.assertEqual(draft, before)
        self.assertEqual(first.assembly.provenance, second.assembly.provenance)
        self.assertEqual(first.config.provenance, second.config.provenance)
        self.assertEqual(first.config.budget_rule, second.config.budget_rule)
        self.assertEqual(first.config.round_instrument_policies, second.config.round_instrument_policies)
        self.assertEqual(first.config.round_exit_thresholds, second.config.round_exit_thresholds)
        self.assertEqual(first.config.timing, second.config.timing)
        self.assertEqual(first.assembly.valuation_snapshot, second.assembly.valuation_snapshot)
        self.assertEqual(first.assembly.bidding_snapshot, second.assembly.bidding_snapshot)

    def test_default_round_policies_are_six_none(self) -> None:
        policies: tuple[InstrumentPolicy, ...] = default_round_policies()
        self.assertEqual(len(policies), 6)
        for policy in policies:
            self.assertIs(policy.mode, InstrumentPolicyMode.NONE)
            self.assertEqual(policy.primary_order, ())
            self.assertEqual(policy.fallback_order, ())


if __name__ == "__main__":
    unittest.main()
