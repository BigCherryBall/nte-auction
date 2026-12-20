"""出价模型只读参数快照测试：ParameterKind / ModelParameter / ModelSnapshot。"""

from __future__ import annotations

import unittest
from dataclasses import FrozenInstanceError, replace

import nte_auction.models as models_package
import nte_auction.models.bidding as bidding_package
from nte_auction.models import (
    ModelParameter,
    ModelSnapshot,
    ParameterKind,
    snapshot,
)
from nte_auction.models.bidding import (
    ModelParameter as BiddingModelParameter,
    ModelSnapshot as BiddingModelSnapshot,
    ParameterKind as BiddingParameterKind,
)


_VALUE_FIELD_BY_KIND: dict[ParameterKind, str] = {
    ParameterKind.INT: "int_value",
    ParameterKind.FLOAT: "float_value",
    ParameterKind.BOOL: "bool_value",
    ParameterKind.STRING: "string_value",
    ParameterKind.INT_TUPLE: "int_values",
    ParameterKind.FLOAT_TUPLE: "float_values",
}


def _assert_only_active_value_field(
    case: unittest.TestCase, parameter: ModelParameter, active_field: str
) -> None:
    """断言除当前 kind 的值字段外，其余五个值字段都严格保持默认值。"""
    if active_field != "int_value":
        case.assertEqual(parameter.int_value, 0)
        case.assertIs(type(parameter.int_value), int)
    if active_field != "float_value":
        case.assertEqual(parameter.float_value, 0.0)
        case.assertIs(type(parameter.float_value), float)
    if active_field != "bool_value":
        case.assertIs(parameter.bool_value, False)
    if active_field != "string_value":
        case.assertEqual(parameter.string_value, "")
        case.assertIs(type(parameter.string_value), str)
    if active_field != "int_values":
        case.assertEqual(parameter.int_values, ())
        case.assertIs(type(parameter.int_values), tuple)
    if active_field != "float_values":
        case.assertEqual(parameter.float_values, ())
        case.assertIs(type(parameter.float_values), tuple)


def _rebuild_parameter(parameter: ModelParameter) -> ModelParameter:
    """只按 kind 及其对应值字段重建参数（模拟存储层往返）。"""
    kind: ParameterKind = ParameterKind(parameter.kind.value)
    if kind is ParameterKind.INT:
        return ModelParameter(
            name=parameter.name, kind=kind, int_value=parameter.int_value
        )
    if kind is ParameterKind.FLOAT:
        return ModelParameter(
            name=parameter.name, kind=kind, float_value=parameter.float_value
        )
    if kind is ParameterKind.BOOL:
        return ModelParameter(
            name=parameter.name, kind=kind, bool_value=parameter.bool_value
        )
    if kind is ParameterKind.STRING:
        return ModelParameter(
            name=parameter.name, kind=kind, string_value=parameter.string_value
        )
    if kind is ParameterKind.INT_TUPLE:
        return ModelParameter(
            name=parameter.name, kind=kind, int_values=parameter.int_values
        )
    return ModelParameter(
        name=parameter.name, kind=kind, float_values=parameter.float_values
    )


class ParameterKindTest(unittest.TestCase):
    def test_kind_values(self) -> None:
        self.assertEqual(
            {kind.name: kind.value for kind in ParameterKind},
            {
                "INT": "int",
                "FLOAT": "float",
                "BOOL": "bool",
                "STRING": "string",
                "INT_TUPLE": "int_tuple",
                "FLOAT_TUPLE": "float_tuple",
            },
        )
        self.assertEqual(len(ParameterKind), 6)
        for kind in ParameterKind:
            self.assertIs(ParameterKind(kind.value), kind)


class ModelParameterFactoryTest(unittest.TestCase):
    def test_from_int(self) -> None:
        for value in (0, 42, -7):
            with self.subTest(value=value):
                parameter: ModelParameter = ModelParameter.from_int("limit", value)
                self.assertEqual(parameter.name, "limit")
                self.assertIs(parameter.kind, ParameterKind.INT)
                self.assertEqual(parameter.int_value, value)
                self.assertIs(type(parameter.int_value), int)
                _assert_only_active_value_field(self, parameter, "int_value")

    def test_from_float(self) -> None:
        for value in (0.0, 0.1, -2.5, 1.0, 1e300):
            with self.subTest(value=value):
                parameter: ModelParameter = ModelParameter.from_float("ratio", value)
                self.assertEqual(parameter.name, "ratio")
                self.assertIs(parameter.kind, ParameterKind.FLOAT)
                self.assertEqual(parameter.float_value, value)
                self.assertIs(type(parameter.float_value), float)
                _assert_only_active_value_field(self, parameter, "float_value")

    def test_from_bool(self) -> None:
        for value in (False, True):
            with self.subTest(value=value):
                parameter: ModelParameter = ModelParameter.from_bool("enabled", value)
                self.assertEqual(parameter.name, "enabled")
                self.assertIs(parameter.kind, ParameterKind.BOOL)
                self.assertIs(parameter.bool_value, value)
                self.assertIs(type(parameter.bool_value), bool)
                _assert_only_active_value_field(self, parameter, "bool_value")

    def test_from_string(self) -> None:
        for value in ("", "ok", "中文", "line1\nline2"):
            with self.subTest(value=value):
                parameter: ModelParameter = ModelParameter.from_string("label", value)
                self.assertEqual(parameter.name, "label")
                self.assertIs(parameter.kind, ParameterKind.STRING)
                self.assertEqual(parameter.string_value, value)
                self.assertIs(type(parameter.string_value), str)
                _assert_only_active_value_field(self, parameter, "string_value")

    def test_from_int_tuple(self) -> None:
        values_list: tuple[tuple[int, ...], ...] = (
            (),
            (0,),
            (1, -2, 3),
            (3, 1, 2, 1),
            (55, 65, 80, 95, 100, 100),
        )
        for values in values_list:
            with self.subTest(values=values):
                parameter: ModelParameter = ModelParameter.from_int_tuple(
                    "rounds", values
                )
                self.assertEqual(parameter.name, "rounds")
                self.assertIs(parameter.kind, ParameterKind.INT_TUPLE)
                self.assertEqual(parameter.int_values, values)
                self.assertIs(type(parameter.int_values), tuple)
                for item in parameter.int_values:
                    self.assertIs(type(item), int)
                _assert_only_active_value_field(self, parameter, "int_values")

    def test_from_float_tuple(self) -> None:
        values_list: tuple[tuple[float, ...], ...] = (
            (),
            (0.0,),
            (0.2, 0.3, 0.45),
            (1.0, -0.5, 2.25),
            (0.25, 0.25, 0.5),
        )
        for values in values_list:
            with self.subTest(values=values):
                parameter: ModelParameter = ModelParameter.from_float_tuple(
                    "weights", values
                )
                self.assertEqual(parameter.name, "weights")
                self.assertIs(parameter.kind, ParameterKind.FLOAT_TUPLE)
                self.assertEqual(parameter.float_values, values)
                self.assertIs(type(parameter.float_values), tuple)
                for item in parameter.float_values:
                    self.assertIs(type(item), float)
                _assert_only_active_value_field(self, parameter, "float_values")

    def test_direct_construction_equals_factories(self) -> None:
        cases: tuple[tuple[ModelParameter, ModelParameter], ...] = (
            (
                ModelParameter.from_int("v", 5),
                ModelParameter(name="v", kind=ParameterKind.INT, int_value=5),
            ),
            (
                ModelParameter.from_float("v", 0.5),
                ModelParameter(name="v", kind=ParameterKind.FLOAT, float_value=0.5),
            ),
            (
                ModelParameter.from_bool("v", True),
                ModelParameter(name="v", kind=ParameterKind.BOOL, bool_value=True),
            ),
            (
                ModelParameter.from_string("v", "abc"),
                ModelParameter(
                    name="v", kind=ParameterKind.STRING, string_value="abc"
                ),
            ),
            (
                ModelParameter.from_int_tuple("v", (1, 2)),
                ModelParameter(
                    name="v", kind=ParameterKind.INT_TUPLE, int_values=(1, 2)
                ),
            ),
            (
                ModelParameter.from_float_tuple("v", (0.5, 1.5)),
                ModelParameter(
                    name="v",
                    kind=ParameterKind.FLOAT_TUPLE,
                    float_values=(0.5, 1.5),
                ),
            ),
        )
        for factory_built, direct_built in cases:
            with self.subTest(kind=factory_built.kind):
                self.assertEqual(factory_built, direct_built)
                self.assertEqual(hash(factory_built), hash(direct_built))

    def test_explicit_default_fields_are_accepted(self) -> None:
        explicit: ModelParameter = ModelParameter(
            name="limit",
            kind=ParameterKind.INT,
            int_value=5,
            float_value=0.0,
            bool_value=False,
            string_value="",
            int_values=(),
            float_values=(),
        )
        self.assertEqual(explicit, ModelParameter.from_int("limit", 5))

    def test_roundtrip_from_kind_and_value_field(self) -> None:
        samples: tuple[ModelParameter, ...] = (
            ModelParameter.from_int("count", -2),
            ModelParameter.from_float("ratio", 0.125),
            ModelParameter.from_bool("enabled", True),
            ModelParameter.from_string("label", "标准"),
            ModelParameter.from_int_tuple("rounds", (1, 2, 2, 3)),
            ModelParameter.from_float_tuple("weights", (0.25, 0.75)),
        )
        for sample in samples:
            with self.subTest(kind=sample.kind):
                rebuilt: ModelParameter = _rebuild_parameter(sample)
                self.assertEqual(rebuilt, sample)
                self.assertEqual(hash(rebuilt), hash(sample))
                _assert_only_active_value_field(
                    self, rebuilt, _VALUE_FIELD_BY_KIND[sample.kind]
                )

    def test_parameter_is_frozen_and_hashable(self) -> None:
        parameter: ModelParameter = ModelParameter.from_float_tuple(
            "weights", (0.25, 0.75)
        )
        with self.assertRaises(FrozenInstanceError):
            parameter.name = "other"
        with self.assertRaises(FrozenInstanceError):
            parameter.kind = ParameterKind.INT
        with self.assertRaises(FrozenInstanceError):
            parameter.float_values = (1.0,)
        self.assertFalse(hasattr(parameter, "__dict__"))
        self.assertEqual({parameter, replace(parameter)}, {parameter})
        self.assertEqual(hash(parameter), hash(replace(parameter)))


class ModelParameterValidationTest(unittest.TestCase):
    def test_invalid_name_rejected(self) -> None:
        for bad_name in ("", "   ", "\t\n", 123, None, b"name"):
            with self.subTest(bad_name=bad_name):
                with self.assertRaises(ValueError):
                    ModelParameter.from_int(bad_name, 1)
                with self.assertRaises(ValueError):
                    ModelParameter(
                        name=bad_name, kind=ParameterKind.INT, int_value=1
                    )

    def test_invalid_kind_rejected(self) -> None:
        for bad_kind in ("int", None, 1, ParameterKind.INT.value):
            with self.subTest(bad_kind=bad_kind):
                with self.assertRaises(ValueError):
                    ModelParameter(name="x", kind=bad_kind, int_value=1)

    def test_int_rejects_bool_and_non_int(self) -> None:
        for bad_value in (True, False, 1.0, "1", None):
            with self.subTest(bad_value=bad_value):
                with self.assertRaises(ValueError):
                    ModelParameter.from_int("x", bad_value)
                with self.assertRaises(ValueError):
                    ModelParameter(
                        name="x", kind=ParameterKind.INT, int_value=bad_value
                    )

    def test_float_requires_finite_float(self) -> None:
        for bad_value in (
            float("nan"),
            float("inf"),
            float("-inf"),
            1,
            0,
            True,
            "0.5",
            None,
        ):
            with self.subTest(bad_value=bad_value):
                with self.assertRaises(ValueError):
                    ModelParameter.from_float("x", bad_value)
                with self.assertRaises(ValueError):
                    ModelParameter(
                        name="x", kind=ParameterKind.FLOAT, float_value=bad_value
                    )

    def test_bool_requires_bool(self) -> None:
        for bad_value in (1, 0, 1.0, "true", None):
            with self.subTest(bad_value=bad_value):
                with self.assertRaises(ValueError):
                    ModelParameter.from_bool("x", bad_value)
                with self.assertRaises(ValueError):
                    ModelParameter(
                        name="x", kind=ParameterKind.BOOL, bool_value=bad_value
                    )

    def test_string_requires_str(self) -> None:
        for bad_value in (1, 0, 1.0, True, b"x", None, ["x"]):
            with self.subTest(bad_value=bad_value):
                with self.assertRaises(ValueError):
                    ModelParameter.from_string("x", bad_value)
                with self.assertRaises(ValueError):
                    ModelParameter(
                        name="x", kind=ParameterKind.STRING, string_value=bad_value
                    )

    def test_int_tuple_requires_tuple_of_non_bool_int(self) -> None:
        for bad_values in (
            [1, 2],
            5,
            "12",
            None,
            (1, True),
            (True,),
            (1, False),
            (1, 2.0),
            ("1",),
            (1, [2]),
        ):
            with self.subTest(bad_values=bad_values):
                with self.assertRaises(ValueError):
                    ModelParameter.from_int_tuple("x", bad_values)
                with self.assertRaises(ValueError):
                    ModelParameter(
                        name="x",
                        kind=ParameterKind.INT_TUPLE,
                        int_values=bad_values,
                    )

    def test_float_tuple_requires_tuple_of_finite_float(self) -> None:
        for bad_values in (
            [0.5],
            0.5,
            "0.5",
            None,
            (1,),
            (0,),
            (True,),
            (0.5, 1),
            (0.5, "0.5"),
            (float("nan"),),
            (0.5, float("inf")),
            (float("-inf"),),
        ):
            with self.subTest(bad_values=bad_values):
                with self.assertRaises(ValueError):
                    ModelParameter.from_float_tuple("x", bad_values)
                with self.assertRaises(ValueError):
                    ModelParameter(
                        name="x",
                        kind=ParameterKind.FLOAT_TUPLE,
                        float_values=bad_values,
                    )

    def test_non_default_extra_value_fields_rejected(self) -> None:
        int_parameter: ModelParameter = ModelParameter.from_int("x", 1)
        with self.assertRaises(ValueError):
            replace(int_parameter, float_value=1.0)
        with self.assertRaises(ValueError):
            replace(int_parameter, bool_value=True)
        with self.assertRaises(ValueError):
            replace(int_parameter, string_value="x")
        with self.assertRaises(ValueError):
            replace(int_parameter, int_values=(1,))
        with self.assertRaises(ValueError):
            replace(int_parameter, float_values=(1.0,))

        float_parameter: ModelParameter = ModelParameter.from_float("x", 0.5)
        with self.assertRaises(ValueError):
            replace(float_parameter, int_value=1)
        with self.assertRaises(ValueError):
            replace(float_parameter, bool_value=True)
        with self.assertRaises(ValueError):
            replace(float_parameter, string_value="x")
        with self.assertRaises(ValueError):
            replace(float_parameter, int_values=(1,))
        with self.assertRaises(ValueError):
            replace(float_parameter, float_values=(1.0,))

        bool_parameter: ModelParameter = ModelParameter.from_bool("x", True)
        with self.assertRaises(ValueError):
            replace(bool_parameter, int_value=1)
        with self.assertRaises(ValueError):
            replace(bool_parameter, float_value=1.0)
        with self.assertRaises(ValueError):
            replace(bool_parameter, string_value="x")
        with self.assertRaises(ValueError):
            replace(bool_parameter, int_values=(1,))
        with self.assertRaises(ValueError):
            replace(bool_parameter, float_values=(1.0,))

        string_parameter: ModelParameter = ModelParameter.from_string("x", "abc")
        with self.assertRaises(ValueError):
            replace(string_parameter, int_value=1)
        with self.assertRaises(ValueError):
            replace(string_parameter, float_value=1.0)
        with self.assertRaises(ValueError):
            replace(string_parameter, bool_value=True)
        with self.assertRaises(ValueError):
            replace(string_parameter, int_values=(1,))
        with self.assertRaises(ValueError):
            replace(string_parameter, float_values=(1.0,))

        int_tuple_parameter: ModelParameter = ModelParameter.from_int_tuple("x", (1,))
        with self.assertRaises(ValueError):
            replace(int_tuple_parameter, int_value=1)
        with self.assertRaises(ValueError):
            replace(int_tuple_parameter, float_value=1.0)
        with self.assertRaises(ValueError):
            replace(int_tuple_parameter, bool_value=True)
        with self.assertRaises(ValueError):
            replace(int_tuple_parameter, string_value="x")
        with self.assertRaises(ValueError):
            replace(int_tuple_parameter, float_values=(1.0,))

        float_tuple_parameter: ModelParameter = ModelParameter.from_float_tuple(
            "x", (0.5,)
        )
        with self.assertRaises(ValueError):
            replace(float_tuple_parameter, int_value=1)
        with self.assertRaises(ValueError):
            replace(float_tuple_parameter, float_value=1.0)
        with self.assertRaises(ValueError):
            replace(float_tuple_parameter, bool_value=True)
        with self.assertRaises(ValueError):
            replace(float_tuple_parameter, string_value="x")
        with self.assertRaises(ValueError):
            replace(float_tuple_parameter, int_values=(1,))

    def test_non_current_fields_must_be_exact_default_types(self) -> None:
        with self.assertRaises(ValueError):
            replace(ModelParameter.from_int("x", 1), float_value=0)
        with self.assertRaises(ValueError):
            replace(ModelParameter.from_int("x", 1), int_values=[1])
        with self.assertRaises(ValueError):
            replace(ModelParameter.from_float("x", 0.5), int_value=False)
        with self.assertRaises(ValueError):
            replace(ModelParameter.from_bool("x", True), int_value=0.0)
        with self.assertRaises(ValueError):
            replace(ModelParameter.from_string("x", "v"), bool_value=0)
        with self.assertRaises(ValueError):
            replace(ModelParameter.from_int_tuple("x", (1,)), int_value=False)
        with self.assertRaises(ValueError):
            replace(ModelParameter.from_float_tuple("x", (0.5,)), int_values=[])


class ModelSnapshotTest(unittest.TestCase):
    def test_defaults_and_fields(self) -> None:
        snapshot: ModelSnapshot = ModelSnapshot(model_id="simple_linear")
        self.assertEqual(snapshot.model_id, "simple_linear")
        self.assertEqual(snapshot.config_name, "")
        self.assertEqual(snapshot.parameters, ())
        self.assertIs(type(snapshot.config_name), str)
        self.assertIs(type(snapshot.parameters), tuple)

    def test_config_name_allows_empty_and_named(self) -> None:
        empty: ModelSnapshot = ModelSnapshot(model_id="m", config_name="")
        named: ModelSnapshot = ModelSnapshot(model_id="m", config_name="standard")
        self.assertEqual(empty.config_name, "")
        self.assertEqual(named.config_name, "standard")
        for bad_name in (None, 1, True, b"standard", ["standard"]):
            with self.subTest(bad_name=bad_name):
                with self.assertRaises(ValueError):
                    ModelSnapshot(model_id="m", config_name=bad_name)

    def test_model_id_validation(self) -> None:
        self.assertEqual(ModelSnapshot(model_id="m").model_id, "m")
        for bad_id in ("", "   ", "\t\n", 1, None, b"m"):
            with self.subTest(bad_id=bad_id):
                with self.assertRaises(ValueError):
                    ModelSnapshot(model_id=bad_id)

    def test_parameters_must_be_tuple_of_model_parameter(self) -> None:
        parameter: ModelParameter = ModelParameter.from_int("a", 1)
        valid: ModelSnapshot = ModelSnapshot(model_id="m", parameters=(parameter,))
        self.assertEqual(valid.parameters, (parameter,))
        for bad_parameters in (
            [parameter],
            (parameter, "b"),
            (parameter, None),
            ("b",),
            ({"name": "a"},),
            parameter,
        ):
            with self.subTest(bad_parameters=bad_parameters):
                with self.assertRaises(ValueError):
                    ModelSnapshot(model_id="m", parameters=bad_parameters)

    def test_duplicate_parameter_names_rejected(self) -> None:
        cases: tuple[tuple[ModelParameter, ...], ...] = (
            (
                ModelParameter.from_int("a", 1),
                ModelParameter.from_int("a", 2),
            ),
            (
                ModelParameter.from_int("a", 1),
                ModelParameter.from_float("a", 0.5),
            ),
            (
                ModelParameter.from_int("first", 1),
                ModelParameter.from_string("a", "x"),
                ModelParameter.from_bool("a", True),
            ),
        )
        for parameters in cases:
            with self.subTest(parameters=parameters):
                with self.assertRaises(ValueError):
                    ModelSnapshot(model_id="m", parameters=parameters)

    def test_parameter_order_preserved(self) -> None:
        parameters: tuple[ModelParameter, ...] = (
            ModelParameter.from_int("z_last", 1),
            ModelParameter.from_float("a_first", 0.5),
            ModelParameter.from_string("m_mid", "x"),
            ModelParameter.from_int_tuple("b_tuple", (90, 10, 50)),
        )
        snapshot: ModelSnapshot = ModelSnapshot(
            model_id="m", config_name="preset", parameters=parameters
        )
        self.assertEqual(snapshot.parameters, parameters)
        self.assertEqual(
            [parameter.name for parameter in snapshot.parameters],
            ["z_last", "a_first", "m_mid", "b_tuple"],
        )
        self.assertEqual(snapshot.parameters[3].int_values, (90, 10, 50))

    def test_snapshot_is_frozen_and_hashable(self) -> None:
        parameters: tuple[ModelParameter, ...] = (
            ModelParameter.from_int("a", 1),
            ModelParameter.from_bool("b", True),
        )
        snapshot: ModelSnapshot = ModelSnapshot(
            model_id="m", config_name="preset", parameters=parameters
        )
        with self.assertRaises(FrozenInstanceError):
            snapshot.model_id = "other"
        with self.assertRaises(FrozenInstanceError):
            snapshot.config_name = "other"
        with self.assertRaises(FrozenInstanceError):
            snapshot.parameters = ()
        with self.assertRaises(FrozenInstanceError):
            snapshot.parameters[0].int_value = 2
        self.assertFalse(hasattr(snapshot, "__dict__"))
        rebuilt: ModelSnapshot = ModelSnapshot(
            model_id=snapshot.model_id,
            config_name=snapshot.config_name,
            parameters=tuple(
                _rebuild_parameter(parameter) for parameter in snapshot.parameters
            ),
        )
        self.assertEqual(rebuilt, snapshot)
        self.assertEqual(hash(rebuilt), hash(snapshot))
        self.assertEqual(len({rebuilt, snapshot}), 1)

    def test_snapshot_roundtrip(self) -> None:
        original: ModelSnapshot = ModelSnapshot(
            model_id="demo_model",
            config_name="",
            parameters=(
                ModelParameter.from_int("count", 3),
                ModelParameter.from_float("ratio", -0.25),
                ModelParameter.from_bool("enabled", False),
                ModelParameter.from_string("label", ""),
                ModelParameter.from_int_tuple("rounds", ()),
                ModelParameter.from_float_tuple("weights", (0.5, 0.5)),
            ),
        )
        rebuilt: ModelSnapshot = ModelSnapshot(
            model_id=original.model_id,
            config_name=original.config_name,
            parameters=tuple(
                _rebuild_parameter(parameter) for parameter in original.parameters
            ),
        )
        self.assertEqual(rebuilt, original)
        self.assertEqual(hash(rebuilt), hash(original))


class SnapshotExportTest(unittest.TestCase):
    def test_models_package_exports(self) -> None:
        self.assertIs(models_package.ParameterKind, snapshot.ParameterKind)
        self.assertIs(models_package.ModelParameter, snapshot.ModelParameter)
        self.assertIs(models_package.ModelSnapshot, snapshot.ModelSnapshot)
        for name in ("ParameterKind", "ModelParameter", "ModelSnapshot"):
            self.assertIn(name, models_package.__all__)
        self.assertEqual(
            len(models_package.__all__), len(set(models_package.__all__))
        )
        for name in models_package.__all__:
            self.assertTrue(hasattr(models_package, name), name)

    def test_bidding_package_exports(self) -> None:
        self.assertIs(BiddingParameterKind, snapshot.ParameterKind)
        self.assertIs(BiddingModelParameter, snapshot.ModelParameter)
        self.assertIs(BiddingModelSnapshot, snapshot.ModelSnapshot)
        for name in ("ParameterKind", "ModelParameter", "ModelSnapshot"):
            self.assertIn(name, bidding_package.__all__)
            self.assertIs(getattr(bidding_package, name), getattr(snapshot, name))
        self.assertEqual(
            len(bidding_package.__all__), len(set(bidding_package.__all__))
        )
        for name in bidding_package.__all__:
            self.assertTrue(hasattr(bidding_package, name), name)

    def test_existing_exports_preserved(self) -> None:
        previous_models_exports: set[str] = {
            "BaseModel",
            "ALL_GRID_SHAPES",
            "CatalogError",
            "CatalogItem",
            "CatalogView",
            "FieldBuff",
            "ForwardModel",
            "GridPos",
            "GridShape",
            "GRID_COLS",
            "GRID_ROWS",
            "ItemType",
            "JsonCatalog",
            "MAX_ROUND",
            "MIN_ROUND",
            "Quality",
            "ROUND_FACTORS",
            "estimate_total_cells",
            "select_last_grid_item",
        }
        previous_bidding_exports: set[str] = {
            "AssistantRole",
            "BiddingIntent",
            "BiddingModel",
            "BiddingModelInput",
            "BiddingModelOutput",
            "BudgetRule",
            "BudgetView",
            "Player",
            "ValueView",
            "compute_budget",
            "compute_special_adjust",
        }
        self.assertTrue(previous_models_exports <= set(models_package.__all__))
        self.assertTrue(previous_bidding_exports <= set(bidding_package.__all__))


if __name__ == "__main__":
    unittest.main()
