"""估价模型只读参数快照测试：EstimationModel / Placeholder / SingleCellAverage / WeightTable。"""

from __future__ import annotations

import hashlib
import inspect
import json
import tempfile
import unittest
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

from nte_auction.common.debug import DebugTrace, trace_scope
from nte_auction.models.snapshot import ModelParameter, ModelSnapshot, ParameterKind
from nte_auction.models.valuation import (
    EstimationModel,
    EstimationModelInput,
    EstimationModelOutput,
    PlaceholderEstimationModel,
    SingleCellAverageModel,
)
from nte_auction.models.valuation.config import ConfigError
from nte_auction.models.valuation.single_cell_average import (
    SingleCellAverageParameters,
    SpecialInferenceRule,
    WeightTable,
)

_LONG_DESCRIPTION: str = (
    "第二条规则（长中文描述）：当 4 格均价严格大于 123,456 时，推断至少存在一件"
    "“绝对是亲手钓的鱼”（item_id=138）；本说明仅用于验证快照完整保留长中文、标点、"
    "括号、引号与数字，不截断、不转义丢失，也不参与算法。"
    + "补充说明：均价严格大于阈值，边界取严格大于，等于阈值不触发。" * 3
)


def _write_custom_config(
    directory: Path,
    name: str = "custom_probe",
    *,
    point_estimator: str = "quantile",
    quantile: float = 0.42,
    min_estimate: int = 2_000,
    max_estimate: int = 12_345_678,
    calibration_version: str = "calib_v2",
) -> str:
    (directory / f"{name}.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "name": name,
                "display_name": "自定义展示名",
                "description": "自定义描述（不应进入快照）",
                "report": {
                    "point_estimator": point_estimator,
                    "quantile": quantile,
                },
                "bounds": {
                    "min_estimate": min_estimate,
                    "max_estimate": max_estimate,
                },
                "prior": {"calibration_version": calibration_version},
            }
        ),
        encoding="utf-8",
    )
    return name


def _custom_parameters() -> SingleCellAverageParameters:
    return SingleCellAverageParameters(
        special_value_threshold=1,
        special_per_cell_threshold=1,
        explicit_special_item_ids=frozenset(),
        inference_rules=(
            SpecialInferenceRule(
                cells=9,
                avg_threshold=0,
                inferred_item_id=3,
                description="规则 0：9 格均价 > 0 ⇒ 至少一件夜光杯（零阈值边界）",
            ),
            SpecialInferenceRule(
                cells=4,
                avg_threshold=123_456,
                inferred_item_id=138,
                description=_LONG_DESCRIPTION,
            ),
            SpecialInferenceRule(
                cells=1,
                avg_threshold=999_999,
                inferred_item_id=42,
                description="规则 2：含标点与符号 ≤ ≥ → 与中文说明",
            ),
        ),
        mc_samples=1,
        d_total_cells_std=0.0,
        hidden_relative_std=0.0,
    )


def _rule_parameters(index: int, rule: SpecialInferenceRule) -> tuple[ModelParameter, ...]:
    prefix: str = f"inference_rules.{index}"
    return (
        ModelParameter.from_int(f"{prefix}.cells", rule.cells),
        ModelParameter.from_int(f"{prefix}.avg_threshold", rule.avg_threshold),
        ModelParameter.from_int(
            f"{prefix}.inferred_item_id", rule.inferred_item_id
        ),
        ModelParameter.from_string(f"{prefix}.description", rule.description),
    )


class EstimationModelAbstractionTest(unittest.TestCase):
    def test_config_snapshot_is_abstract(self) -> None:
        class ForwardOnlyEstimationModel(EstimationModel):
            def forward(
                self, model_input: EstimationModelInput
            ) -> EstimationModelOutput:
                raise NotImplementedError

            def config_apply(self, config_name: str) -> None:
                raise NotImplementedError

            def config_list(self) -> list[str]:
                return []

        with self.assertRaises(TypeError):
            ForwardOnlyEstimationModel()
        self.assertTrue(inspect.isabstract(ForwardOnlyEstimationModel))
        self.assertIn(
            "config_snapshot", ForwardOnlyEstimationModel.__abstractmethods__
        )
        self.assertEqual(
            EstimationModel.__abstractmethods__,
            frozenset({"forward", "config_apply", "config_list", "config_snapshot"}),
        )
        self.assertFalse(inspect.isabstract(PlaceholderEstimationModel))
        self.assertFalse(inspect.isabstract(SingleCellAverageModel))

    def test_subclass_with_all_four_methods_instantiates(self) -> None:
        class SnapshotEstimationModel(EstimationModel):
            def forward(
                self, model_input: EstimationModelInput
            ) -> EstimationModelOutput:
                raise NotImplementedError

            def config_apply(self, config_name: str) -> None:
                raise NotImplementedError

            def config_list(self) -> list[str]:
                return []

            def config_snapshot(self) -> ModelSnapshot:
                return ModelSnapshot(model_id="stub_estimation", parameters=())

        self.assertFalse(inspect.isabstract(SnapshotEstimationModel))
        model: SnapshotEstimationModel = SnapshotEstimationModel()
        snapshot: ModelSnapshot = model.config_snapshot()
        self.assertEqual(snapshot.model_id, "stub_estimation")
        self.assertEqual(snapshot.parameters, ())
        self.assertEqual(model.config_list(), [])


class PlaceholderConfigSnapshotTest(unittest.TestCase):
    def test_default_snapshot_exact(self) -> None:
        model: PlaceholderEstimationModel = PlaceholderEstimationModel()
        snapshot: ModelSnapshot = model.config_snapshot()
        self.assertIsInstance(snapshot, ModelSnapshot)
        self.assertEqual(snapshot.model_id, "placeholder_estimation")
        self.assertEqual(snapshot.config_name, "standard")
        self.assertEqual(
            snapshot,
            ModelSnapshot(
                model_id="placeholder_estimation",
                config_name="standard",
                parameters=(
                    ModelParameter.from_int("config_schema_version", 1),
                    ModelParameter.from_string("point_estimator", "mean"),
                    ModelParameter.from_float("report_quantile", 0.5),
                    ModelParameter.from_int("bounds_min_estimate", 1_314),
                    ModelParameter.from_int("bounds_max_estimate", 50_000_000),
                    ModelParameter.from_string("calibration_version", "pending_data"),
                ),
            ),
        )
        self.assertEqual(
            [(parameter.name, parameter.kind) for parameter in snapshot.parameters],
            [
                ("config_schema_version", ParameterKind.INT),
                ("point_estimator", ParameterKind.STRING),
                ("report_quantile", ParameterKind.FLOAT),
                ("bounds_min_estimate", ParameterKind.INT),
                ("bounds_max_estimate", ParameterKind.INT),
                ("calibration_version", ParameterKind.STRING),
            ],
        )
        self.assertEqual(len(snapshot.parameters), 6)
        names: list[str] = [parameter.name for parameter in snapshot.parameters]
        for excluded in ("config_name", "name", "display_name", "description", "source"):
            self.assertNotIn(excluded, names)

    def test_aggressive_switch_reflected(self) -> None:
        model: PlaceholderEstimationModel = PlaceholderEstimationModel()
        standard: ModelSnapshot = model.config_snapshot()
        model.config_apply("aggressive")
        aggressive: ModelSnapshot = model.config_snapshot()
        self.assertEqual(aggressive.model_id, "placeholder_estimation")
        self.assertEqual(aggressive.config_name, "aggressive")
        by_name: dict[str, ModelParameter] = {
            parameter.name: parameter for parameter in aggressive.parameters
        }
        standard_by_name: dict[str, ModelParameter] = {
            parameter.name: parameter for parameter in standard.parameters
        }
        self.assertEqual(by_name["point_estimator"].kind, ParameterKind.STRING)
        self.assertEqual(by_name["point_estimator"].string_value, "quantile")
        self.assertEqual(by_name["report_quantile"].kind, ParameterKind.FLOAT)
        self.assertEqual(by_name["report_quantile"].float_value, 0.75)
        for name in (
            "config_schema_version",
            "bounds_min_estimate",
            "bounds_max_estimate",
            "calibration_version",
        ):
            self.assertEqual(by_name[name], standard_by_name[name])
        self.assertNotEqual(aggressive, standard)
        model.config_apply("standard")
        self.assertEqual(model.config_snapshot(), standard)

    def test_custom_config_reflected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_name: str = _write_custom_config(Path(tmp))
            model: PlaceholderEstimationModel = PlaceholderEstimationModel(
                config_dir=Path(tmp), config_name=config_name
            )
            snapshot: ModelSnapshot = model.config_snapshot()
        self.assertEqual(snapshot.model_id, "placeholder_estimation")
        self.assertEqual(snapshot.config_name, "custom_probe")
        self.assertEqual(
            snapshot.parameters,
            (
                ModelParameter.from_int("config_schema_version", 1),
                ModelParameter.from_string("point_estimator", "quantile"),
                ModelParameter.from_float("report_quantile", 0.42),
                ModelParameter.from_int("bounds_min_estimate", 2_000),
                ModelParameter.from_int("bounds_max_estimate", 12_345_678),
                ModelParameter.from_string("calibration_version", "calib_v2"),
            ),
        )

    def test_empty_config_dir_raises_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            model: PlaceholderEstimationModel = PlaceholderEstimationModel(
                config_dir=Path(tmp)
            )
            self.assertEqual(model.config_list(), [])
            self.assertIsNone(model.current_config())
            with self.assertRaises(ConfigError):
                model.config_snapshot()
            with self.assertRaises(ConfigError):
                model.forward(EstimationModelInput(grid=[], round=1))

    def test_repeated_calls_fresh_immutable_and_side_effect_free(self) -> None:
        model: PlaceholderEstimationModel = PlaceholderEstimationModel()
        model_input: EstimationModelInput = EstimationModelInput(grid=[], round=1)
        before: EstimationModelOutput = model.forward(model_input)
        first: ModelSnapshot = model.config_snapshot()
        second: ModelSnapshot = model.config_snapshot()
        after: EstimationModelOutput = model.forward(model_input)
        self.assertEqual(before, after)
        self.assertEqual(first, second)
        self.assertEqual(hash(first), hash(second))
        self.assertIsNot(first, second)
        self.assertIsNot(first.parameters, second.parameters)
        for left, right in zip(first.parameters, second.parameters):
            self.assertEqual(left, right)
            self.assertIsNot(left, right)
        with self.assertRaises(FrozenInstanceError):
            first.model_id = "other"
        with self.assertRaises(FrozenInstanceError):
            first.config_name = "aggressive"
        with self.assertRaises(FrozenInstanceError):
            first.parameters = ()
        with self.assertRaises(FrozenInstanceError):
            first.parameters[0].int_value = 2
        trace: DebugTrace = DebugTrace(name="valuation-placeholder-snapshot", max_events=50)
        with trace_scope(trace):
            during: ModelSnapshot = model.config_snapshot()
        self.assertEqual(trace.events, ())
        self.assertEqual(during, first)


class SingleCellAverageConfigSnapshotTest(unittest.TestCase):
    def test_default_standard_snapshot_exact(self) -> None:
        model: SingleCellAverageModel = SingleCellAverageModel()
        snapshot: ModelSnapshot = model.config_snapshot()
        default_digest: str = WeightTable.load_default().digest_sha256()
        self.assertEqual(snapshot.model_id, "single_cell_average")
        self.assertEqual(snapshot.config_name, "standard")
        self.assertEqual(
            snapshot,
            ModelSnapshot(
                model_id="single_cell_average",
                config_name="standard",
                parameters=(
                    ModelParameter.from_int("config_schema_version", 1),
                    ModelParameter.from_string("point_estimator", "mean"),
                    ModelParameter.from_float("report_quantile", 0.5),
                    ModelParameter.from_int("bounds_min_estimate", 1_314),
                    ModelParameter.from_int("bounds_max_estimate", 50_000_000),
                    ModelParameter.from_string("calibration_version", "pending_data"),
                    ModelParameter.from_int("special_value_threshold", 1_000_000),
                    ModelParameter.from_int("special_per_cell_threshold", 300_000),
                    ModelParameter.from_int_tuple(
                        "explicit_special_item_ids", (1, 138)
                    ),
                    ModelParameter.from_int("inference_rule_count", 1),
                    ModelParameter.from_int("inference_rules.0.cells", 9),
                    ModelParameter.from_int("inference_rules.0.avg_threshold", 260_423),
                    ModelParameter.from_int("inference_rules.0.inferred_item_id", 3),
                    ModelParameter.from_string(
                        "inference_rules.0.description",
                        "9 格均价 > 260,423 ⇒ 至少一件夜光杯",
                    ),
                    ModelParameter.from_int("mc_samples", 2_000),
                    ModelParameter.from_float("d_total_cells_std", 15.0),
                    ModelParameter.from_float("hidden_relative_std", 0.35),
                    ModelParameter.from_string("weights_digest", default_digest),
                    ModelParameter.from_int("weights_count", 227),
                ),
            ),
        )

    def test_default_names_order_kinds_and_exclusions(self) -> None:
        snapshot: ModelSnapshot = SingleCellAverageModel().config_snapshot()
        expected_order: list[tuple[str, ParameterKind]] = [
            ("config_schema_version", ParameterKind.INT),
            ("point_estimator", ParameterKind.STRING),
            ("report_quantile", ParameterKind.FLOAT),
            ("bounds_min_estimate", ParameterKind.INT),
            ("bounds_max_estimate", ParameterKind.INT),
            ("calibration_version", ParameterKind.STRING),
            ("special_value_threshold", ParameterKind.INT),
            ("special_per_cell_threshold", ParameterKind.INT),
            ("explicit_special_item_ids", ParameterKind.INT_TUPLE),
            ("inference_rule_count", ParameterKind.INT),
            ("inference_rules.0.cells", ParameterKind.INT),
            ("inference_rules.0.avg_threshold", ParameterKind.INT),
            ("inference_rules.0.inferred_item_id", ParameterKind.INT),
            ("inference_rules.0.description", ParameterKind.STRING),
            ("mc_samples", ParameterKind.INT),
            ("d_total_cells_std", ParameterKind.FLOAT),
            ("hidden_relative_std", ParameterKind.FLOAT),
            ("weights_digest", ParameterKind.STRING),
            ("weights_count", ParameterKind.INT),
        ]
        self.assertEqual(
            [(parameter.name, parameter.kind) for parameter in snapshot.parameters],
            expected_order,
        )
        names: list[str] = [parameter.name for parameter in snapshot.parameters]
        self.assertEqual(len(names), 19)
        self.assertEqual(len(names), len(set(names)))
        for excluded in (
            "config_name",
            "name",
            "display_name",
            "description",
            "source",
            "weights",
        ):
            self.assertNotIn(excluded, names)
        self.assertEqual(names.count("weights_digest"), 1)
        self.assertEqual(names.count("weights_count"), 1)

    def test_aggressive_switch_reflected(self) -> None:
        model: SingleCellAverageModel = SingleCellAverageModel()
        standard: ModelSnapshot = model.config_snapshot()
        model.config_apply("aggressive")
        aggressive: ModelSnapshot = model.config_snapshot()
        self.assertEqual(aggressive.model_id, "single_cell_average")
        self.assertEqual(aggressive.config_name, "aggressive")
        by_name: dict[str, ModelParameter] = {
            parameter.name: parameter for parameter in aggressive.parameters
        }
        self.assertEqual(by_name["point_estimator"].kind, ParameterKind.STRING)
        self.assertEqual(by_name["point_estimator"].string_value, "quantile")
        self.assertEqual(by_name["report_quantile"].kind, ParameterKind.FLOAT)
        self.assertEqual(by_name["report_quantile"].float_value, 0.75)
        self.assertEqual(
            [
                parameter
                for parameter in aggressive.parameters
                if parameter.name not in {"point_estimator", "report_quantile"}
            ],
            [
                parameter
                for parameter in standard.parameters
                if parameter.name not in {"point_estimator", "report_quantile"}
            ],
        )
        self.assertNotEqual(aggressive, standard)

        model.config_apply("conservative")
        conservative: ModelSnapshot = model.config_snapshot()
        conservative_by_name: dict[str, ModelParameter] = {
            parameter.name: parameter for parameter in conservative.parameters
        }
        self.assertEqual(conservative.config_name, "conservative")
        self.assertEqual(
            conservative_by_name["point_estimator"].string_value, "quantile"
        )
        self.assertEqual(conservative_by_name["report_quantile"].float_value, 0.25)

        model.config_apply("standard")
        self.assertEqual(model.config_snapshot(), standard)

    def test_weight_digest_and_count_reflect_weight_table(self) -> None:
        base_table: WeightTable = WeightTable({10: 1.25, 3: 0.5, 1: 2.0})
        reordered: WeightTable = WeightTable({1: 2.0, 3: 0.5, 10: 1.25})
        changed_value: WeightTable = WeightTable({1: 2.0, 3: 0.5, 10: 1.26})
        changed_members: WeightTable = WeightTable({1: 2.0, 3: 0.5})

        snapshot: ModelSnapshot = SingleCellAverageModel(
            weights=base_table
        ).config_snapshot()
        by_name: dict[str, ModelParameter] = {
            parameter.name: parameter for parameter in snapshot.parameters
        }
        self.assertEqual(by_name["weights_digest"].kind, ParameterKind.STRING)
        self.assertEqual(
            by_name["weights_digest"].string_value, base_table.digest_sha256()
        )
        self.assertEqual(by_name["weights_digest"].string_value, reordered.digest_sha256())
        self.assertRegex(by_name["weights_digest"].string_value, r"^[0-9a-f]{64}$")
        self.assertEqual(by_name["weights_count"].kind, ParameterKind.INT)
        self.assertEqual(by_name["weights_count"].int_value, 3)
        self.assertNotEqual(
            by_name["weights_digest"].string_value,
            WeightTable.load_default().digest_sha256(),
        )

        reordered_snapshot: ModelSnapshot = SingleCellAverageModel(
            weights=reordered
        ).config_snapshot()
        self.assertEqual(reordered_snapshot, snapshot)

        changed_snapshot: ModelSnapshot = SingleCellAverageModel(
            weights=changed_value
        ).config_snapshot()
        changed_by_name: dict[str, ModelParameter] = {
            parameter.name: parameter for parameter in changed_snapshot.parameters
        }
        self.assertNotEqual(
            changed_by_name["weights_digest"].string_value,
            by_name["weights_digest"].string_value,
        )
        self.assertEqual(changed_by_name["weights_count"].int_value, 3)

        fewer_snapshot: ModelSnapshot = SingleCellAverageModel(
            weights=changed_members
        ).config_snapshot()
        fewer_by_name: dict[str, ModelParameter] = {
            parameter.name: parameter for parameter in fewer_snapshot.parameters
        }
        self.assertNotEqual(
            fewer_by_name["weights_digest"].string_value,
            by_name["weights_digest"].string_value,
        )
        self.assertEqual(fewer_by_name["weights_count"].int_value, 2)

        empty_snapshot: ModelSnapshot = SingleCellAverageModel(
            weights=WeightTable({})
        ).config_snapshot()
        empty_by_name: dict[str, ModelParameter] = {
            parameter.name: parameter for parameter in empty_snapshot.parameters
        }
        self.assertEqual(
            empty_by_name["weights_digest"].string_value,
            hashlib.sha256(b"[]").hexdigest(),
        )
        self.assertEqual(empty_by_name["weights_count"].int_value, 0)

    def test_custom_parameters_config_and_weights_reflected(self) -> None:
        custom_parameters: SingleCellAverageParameters = _custom_parameters()
        custom_weights: WeightTable = WeightTable(
            {138: 0.25, 3: 0.5, 1: 2.0, 42: 1.5}
        )
        with tempfile.TemporaryDirectory() as tmp:
            config_name: str = _write_custom_config(Path(tmp))
            model: SingleCellAverageModel = SingleCellAverageModel(
                weights=custom_weights,
                config_dir=Path(tmp),
                config_name=config_name,
                parameters=custom_parameters,
            )
            snapshot: ModelSnapshot = model.config_snapshot()
        self.assertEqual(snapshot.model_id, "single_cell_average")
        self.assertEqual(snapshot.config_name, "custom_probe")

        expected: list[ModelParameter] = [
            ModelParameter.from_int("config_schema_version", 1),
            ModelParameter.from_string("point_estimator", "quantile"),
            ModelParameter.from_float("report_quantile", 0.42),
            ModelParameter.from_int("bounds_min_estimate", 2_000),
            ModelParameter.from_int("bounds_max_estimate", 12_345_678),
            ModelParameter.from_string("calibration_version", "calib_v2"),
            ModelParameter.from_int("special_value_threshold", 1),
            ModelParameter.from_int("special_per_cell_threshold", 1),
            ModelParameter.from_int_tuple("explicit_special_item_ids", ()),
            ModelParameter.from_int("inference_rule_count", 3),
        ]
        for index, rule in enumerate(custom_parameters.inference_rules):
            expected.extend(_rule_parameters(index, rule))
        expected.extend(
            (
                ModelParameter.from_int("mc_samples", 1),
                ModelParameter.from_float("d_total_cells_std", 0.0),
                ModelParameter.from_float("hidden_relative_std", 0.0),
                ModelParameter.from_string(
                    "weights_digest", custom_weights.digest_sha256()
                ),
                ModelParameter.from_int("weights_count", 4),
            )
        )
        self.assertEqual(snapshot.parameters, tuple(expected))
        self.assertEqual(len(snapshot.parameters), 27)

        by_name: dict[str, ModelParameter] = {
            parameter.name: parameter for parameter in snapshot.parameters
        }
        self.assertEqual(by_name["explicit_special_item_ids"].kind, ParameterKind.INT_TUPLE)
        self.assertEqual(by_name["explicit_special_item_ids"].int_values, ())
        self.assertEqual(by_name["inference_rules.0.avg_threshold"].int_value, 0)
        self.assertEqual(
            by_name["inference_rules.1.description"].string_value, _LONG_DESCRIPTION
        )
        self.assertGreater(len(_LONG_DESCRIPTION), 100)
        self.assertEqual(
            by_name["inference_rules.2.description"].string_value,
            "规则 2：含标点与符号 ≤ ≥ → 与中文说明",
        )
        self.assertEqual(by_name["mc_samples"].int_value, 1)
        self.assertEqual(by_name["d_total_cells_std"].float_value, 0.0)
        self.assertEqual(by_name["d_total_cells_std"].kind, ParameterKind.FLOAT)
        self.assertEqual(by_name["hidden_relative_std"].float_value, 0.0)
        self.assertEqual(by_name["hidden_relative_std"].kind, ParameterKind.FLOAT)
        self.assertEqual(
            by_name["weights_digest"].string_value, custom_weights.digest_sha256()
        )
        self.assertEqual(by_name["weights_count"].int_value, 4)
        string_values: list[str] = [
            parameter.string_value
            for parameter in snapshot.parameters
            if parameter.kind is ParameterKind.STRING
        ]
        self.assertNotIn("自定义展示名", string_values)
        self.assertNotIn("自定义描述（不应进入快照）", string_values)
        self.assertNotIn("custom_probe.json", string_values)

    def test_explicit_special_item_ids_sorted_ascending(self) -> None:
        parameters: SingleCellAverageParameters = replace(
            _custom_parameters(),
            explicit_special_item_ids=frozenset({138, 42, 1, 3}),
        )
        model: SingleCellAverageModel = SingleCellAverageModel(
            parameters=parameters, weights=WeightTable({1: 2.0})
        )
        snapshot: ModelSnapshot = model.config_snapshot()
        by_name: dict[str, ModelParameter] = {
            parameter.name: parameter for parameter in snapshot.parameters
        }
        self.assertEqual(
            by_name["explicit_special_item_ids"].kind, ParameterKind.INT_TUPLE
        )
        self.assertEqual(
            by_name["explicit_special_item_ids"].int_values, (1, 3, 42, 138)
        )
        self.assertEqual(
            [parameter.name for parameter in snapshot.parameters].index(
                "explicit_special_item_ids"
            ),
            8,
        )

    def test_no_inference_rules_expands_nothing(self) -> None:
        parameters: SingleCellAverageParameters = replace(
            _custom_parameters(), inference_rules=()
        )
        model: SingleCellAverageModel = SingleCellAverageModel(
            parameters=parameters, weights=WeightTable({1: 2.0})
        )
        snapshot: ModelSnapshot = model.config_snapshot()
        names: list[str] = [parameter.name for parameter in snapshot.parameters]
        self.assertEqual(len(snapshot.parameters), 15)
        self.assertEqual(names[9], "inference_rule_count")
        self.assertEqual(names[10], "mc_samples")
        self.assertFalse(any(name.startswith("inference_rules.") for name in names))
        by_name: dict[str, ModelParameter] = {
            parameter.name: parameter for parameter in snapshot.parameters
        }
        self.assertEqual(by_name["inference_rule_count"].kind, ParameterKind.INT)
        self.assertEqual(by_name["inference_rule_count"].int_value, 0)

    def test_empty_config_dir_raises_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            model: SingleCellAverageModel = SingleCellAverageModel(
                config_dir=Path(tmp)
            )
            self.assertEqual(model.config_list(), [])
            self.assertIsNone(model.current_config())
            with self.assertRaises(ConfigError):
                model.config_snapshot()
            with self.assertRaises(ConfigError):
                model.forward(EstimationModelInput(grid=[], round=1))

    def test_repeated_calls_fresh_immutable_and_forward_unchanged(self) -> None:
        model: SingleCellAverageModel = SingleCellAverageModel()
        model_input: EstimationModelInput = EstimationModelInput(grid=[], round=1)
        before: EstimationModelOutput = model.forward(model_input)
        first: ModelSnapshot = model.config_snapshot()
        second: ModelSnapshot = model.config_snapshot()
        after: EstimationModelOutput = model.forward(model_input)
        self.assertEqual(before, after)
        self.assertEqual(first, second)
        self.assertEqual(hash(first), hash(second))
        self.assertIsNot(first, second)
        self.assertIsNot(first.parameters, second.parameters)
        for left, right in zip(first.parameters, second.parameters):
            self.assertEqual(left, right)
            self.assertIsNot(left, right)
        with self.assertRaises(FrozenInstanceError):
            first.model_id = "other"
        with self.assertRaises(FrozenInstanceError):
            first.config_name = "aggressive"
        with self.assertRaises(FrozenInstanceError):
            first.parameters = ()
        with self.assertRaises(FrozenInstanceError):
            first.parameters[0].int_value = 99
        with self.assertRaises(FrozenInstanceError):
            first.parameters[-2].string_value = "x"
        trace: DebugTrace = DebugTrace(name="valuation-sca-snapshot", max_events=50)
        with trace_scope(trace):
            during: ModelSnapshot = model.config_snapshot()
        self.assertEqual(trace.events, ())
        self.assertEqual(during, first)

        model.config_apply("aggressive")
        switched: ModelSnapshot = model.config_snapshot()
        self.assertEqual(switched.config_name, "aggressive")
        aggressive_first: EstimationModelOutput = model.forward(model_input)
        aggressive_second: EstimationModelOutput = model.forward(model_input)
        self.assertEqual(aggressive_first.distribution, before.distribution)
        self.assertEqual(aggressive_first, aggressive_second)


class WeightTableDigestTest(unittest.TestCase):
    def test_canonical_algorithm_and_literal_digest(self) -> None:
        table: WeightTable = WeightTable({10: 1.25, 3: 0.5, 1: 2.0})
        digest: str = table.digest_sha256()
        expected: str = hashlib.sha256(
            b"[[1,2.0],[3,0.5],[10,1.25]]"
        ).hexdigest()
        self.assertEqual(digest, expected)
        self.assertEqual(len(digest), 64)
        self.assertEqual(digest, digest.lower())
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertEqual(table.digest_sha256(), digest)
        self.assertEqual(len(table), 3)
        self.assertEqual(table.get(1), 2.0)
        self.assertEqual(table.get(10), 1.25)

    def test_order_independent_same_content(self) -> None:
        first: WeightTable = WeightTable({10: 1.25, 3: 0.5, 1: 2.0})
        second: WeightTable = WeightTable({1: 2.0, 3: 0.5, 10: 1.25})
        from_text: WeightTable = WeightTable.from_text(
            '{"3": 0.5, "10": 1.25, "1": 2}'
        )
        integer_weights: WeightTable = WeightTable({1: 2, 3: 0.5, 10: 1.25})
        self.assertEqual(first.digest_sha256(), second.digest_sha256())
        self.assertEqual(first.digest_sha256(), from_text.digest_sha256())
        self.assertEqual(first.digest_sha256(), integer_weights.digest_sha256())

    def test_value_or_membership_change_changes_digest(self) -> None:
        base: WeightTable = WeightTable({1: 2.0, 3: 0.5, 10: 1.25})
        base_digest: str = base.digest_sha256()
        variants: tuple[WeightTable, ...] = (
            WeightTable({1: 2.0, 3: 0.5, 10: 1.26}),
            WeightTable({1: 2.5, 3: 0.5, 10: 1.25}),
            WeightTable({1: 2.0, 3: 0.5, 10: 1.25, 11: 1.0}),
            WeightTable({1: 2.0, 3: 0.5}),
            WeightTable({}),
        )
        for variant in variants:
            with self.subTest(variant=variant.digest_sha256()):
                self.assertNotEqual(variant.digest_sha256(), base_digest)

    def test_empty_and_default_tables(self) -> None:
        empty: WeightTable = WeightTable({})
        self.assertEqual(len(empty), 0)
        self.assertEqual(
            empty.digest_sha256(), hashlib.sha256(b"[]").hexdigest()
        )
        self.assertRegex(empty.digest_sha256(), r"^[0-9a-f]{64}$")
        default: WeightTable = WeightTable.load_default()
        self.assertEqual(len(default), 227)
        self.assertRegex(default.digest_sha256(), r"^[0-9a-f]{64}$")
        self.assertNotEqual(default.digest_sha256(), empty.digest_sha256())
        self.assertEqual(default.digest_sha256(), default.digest_sha256())


if __name__ == "__main__":
    unittest.main()
