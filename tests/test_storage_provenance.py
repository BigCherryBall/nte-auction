"""P5 运行溯源：RunProvenance / 模型参数快照的契约、落库往返与坏数据。"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
import math
import random
import struct
from dataclasses import replace
from pathlib import Path

from nte_auction.domain.config import RunConfig
from nte_auction.domain.provenance import RunProvenance
from nte_auction.domain.records import GameRecord
from nte_auction.models.catalog import CATALOG_SCHEMA_VERSION
from nte_auction.models.snapshot import (
    ModelParameter,
    ModelSnapshot,
    ParameterKind,
)
from nte_auction.storage import (
    MAX_SQLITE_INT,
    SCHEMA_VERSION,
    SqliteGameStore,
    StorageDataError,
)

from tests.storage_test_helpers import (
    config_variant,
    expected_canonical,
    make_rich_config,
    make_settled_record,
)


def _all_kind_parameters() -> tuple[ModelParameter, ...]:
    return (
        ModelParameter.from_int("zero_int", 0),
        ModelParameter.from_int("negative_int", -123_456_789),
        ModelParameter.from_float("zero_float", 0.0),
        ModelParameter.from_float("negative_float", -1.25),
        ModelParameter.from_bool("false_bool", False),
        ModelParameter.from_bool("true_bool", True),
        ModelParameter.from_string("empty_string", ""),
        ModelParameter.from_string("text_string", "甲：含中文与空格  "),
        ModelParameter.from_int_tuple("empty_ints", ()),
        ModelParameter.from_int_tuple("some_ints", (-2, 0, 999_999_999)),
        ModelParameter.from_float_tuple("empty_floats", ()),
        ModelParameter.from_float_tuple("some_floats", (0.0, -0.5, 1.25)),
    )


class ProvenanceStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path: Path = Path(self._tmp.name)
        self.db_path: Path = self.tmp_path / "provenance.sqlite3"
        self.store: SqliteGameStore = SqliteGameStore(self.db_path)
        self.addCleanup(self.store.close)

    def raw(self) -> sqlite3.Connection:
        connection: sqlite3.Connection = sqlite3.connect(str(self.db_path))
        connection.row_factory = sqlite3.Row
        self.addCleanup(connection.close)
        return connection

    def test_rich_provenance_roundtrips_and_is_normalized(self) -> None:
        record: GameRecord = make_settled_record()
        provenance: RunProvenance | None = record.config.provenance
        self.assertIsNotNone(provenance)
        assert provenance is not None
        self.assertTrue(self.store.save_game(record).ok)
        loaded: GameRecord | None = self.store.get_game(record.game_id)
        self.assertEqual(loaded, expected_canonical(record))
        assert loaded is not None
        self.assertEqual(loaded.config.provenance, provenance)
        self.assertEqual(provenance.catalog_schema_version, CATALOG_SCHEMA_VERSION)
        self.assertEqual(provenance.catalog_schema_version, SCHEMA_VERSION)

        raw = self.raw()
        game_row: sqlite3.Row = raw.execute(
            "SELECT catalog_schema_version FROM games WHERE game_id = ?",
            (record.game_id,),
        ).fetchone()
        self.assertEqual(
            game_row["catalog_schema_version"], provenance.catalog_schema_version
        )
        provenance_row: sqlite3.Row = raw.execute(
            "SELECT * FROM game_provenance WHERE game_id = ?",
            (record.game_id,),
        ).fetchone()
        self.assertEqual(provenance_row["app_version"], "0.1.0-p5-test")
        self.assertEqual(provenance_row["catalog_digest"], "a" * 64)
        self.assertEqual(provenance_row["weights_digest"], provenance.weights_digest)
        self.assertEqual(len(provenance_row["weights_digest"]), 64)
        self.assertEqual(
            provenance_row["calibration_version"], provenance.calibration_version
        )
        self.assertEqual(provenance_row["layout_version"], "2026-12-20.p4.2")

        snapshot_rows: list[sqlite3.Row] = raw.execute(
            "SELECT role, model_id, config_name FROM game_model_snapshots "
            "WHERE game_id = ? ORDER BY role",
            (record.game_id,),
        ).fetchall()
        self.assertEqual(
            [(row["role"], row["model_id"]) for row in snapshot_rows],
            [("bidding", "simple_linear"), ("valuation", "single_cell_average")],
        )
        self.assertEqual(snapshot_rows[1]["config_name"], "standard")

        parameter_rows: list[sqlite3.Row] = raw.execute(
            "SELECT role, seq, name, kind FROM game_model_parameters "
            "WHERE game_id = ? ORDER BY role, seq",
            (record.game_id,),
        ).fetchall()
        valuation_rows: list[sqlite3.Row] = [
            row for row in parameter_rows if row["role"] == "valuation"
        ]
        bidding_rows: list[sqlite3.Row] = [
            row for row in parameter_rows if row["role"] == "bidding"
        ]
        self.assertEqual(
            [(row["name"], row["kind"]) for row in valuation_rows],
            [
                ("config_schema_version", ParameterKind.INT.value),
                ("point_estimator", ParameterKind.STRING.value),
                ("report_quantile", ParameterKind.FLOAT.value),
                ("bounds_min_estimate", ParameterKind.INT.value),
                ("bounds_max_estimate", ParameterKind.INT.value),
                ("calibration_version", ParameterKind.STRING.value),
                ("special_value_threshold", ParameterKind.INT.value),
                ("special_per_cell_threshold", ParameterKind.INT.value),
                ("explicit_special_item_ids", ParameterKind.INT_TUPLE.value),
                ("inference_rule_count", ParameterKind.INT.value),
                ("inference_rules.0.cells", ParameterKind.INT.value),
                ("inference_rules.0.avg_threshold", ParameterKind.INT.value),
                ("inference_rules.0.inferred_item_id", ParameterKind.INT.value),
                ("inference_rules.0.description", ParameterKind.STRING.value),
                ("mc_samples", ParameterKind.INT.value),
                ("d_total_cells_std", ParameterKind.FLOAT.value),
                ("hidden_relative_std", ParameterKind.FLOAT.value),
                ("weights_digest", ParameterKind.STRING.value),
                ("weights_count", ParameterKind.INT.value),
            ],
        )
        self.assertEqual(len(valuation_rows), 19)
        self.assertEqual(len(bidding_rows), 11)
        self.assertEqual(bidding_rows[0]["name"], "exit_small_grid_max")
        self.assertEqual(bidding_rows[0]["kind"], ParameterKind.INT.value)
        self.assertEqual(bidding_rows[6]["name"], "trend_weight")
        self.assertEqual(bidding_rows[6]["kind"], ParameterKind.FLOAT.value)
        self.assertEqual(bidding_rows[7]["name"], "dark_bid_percentages")
        self.assertEqual(bidding_rows[7]["kind"], ParameterKind.INT_TUPLE.value)
        self.assertEqual(bidding_rows[-1]["name"], "opponent_scenario_probabilities")
        self.assertEqual(bidding_rows[-1]["kind"], ParameterKind.FLOAT_TUPLE.value)

        expected_parameter_count: int = len(provenance.valuation_model.parameters) + len(
            provenance.bidding_model.parameters
        )
        self.assertEqual(len(parameter_rows), expected_parameter_count)
        item_count: int = int(
            raw.execute(
                "SELECT COUNT(*) FROM game_model_parameter_items WHERE game_id = ?",
                (record.game_id,),
            ).fetchone()[0]
        )
        expected_items: int = sum(
            len(parameter.int_values) + len(parameter.float_values)
            for parameter in (
                *provenance.valuation_model.parameters,
                *provenance.bidding_model.parameters,
            )
        )
        self.assertEqual(item_count, expected_items)
        self.assertEqual(raw.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_all_parameter_kinds_and_edge_values_roundtrip(self) -> None:
        base: GameRecord = make_settled_record(game_id="game-provenance-edge")
        base_provenance: RunProvenance | None = base.config.provenance
        self.assertIsNotNone(base_provenance)
        assert base_provenance is not None
        parameters: tuple[ModelParameter, ...] = _all_kind_parameters()
        custom_provenance: RunProvenance = replace(
            base_provenance,
            app_version="9.9.9+custom",
            catalog_schema_version=7,
            catalog_digest="custom-catalog-digest",
            weights_digest="custom-weights-digest",
            calibration_version="cal-2026.12",
            layout_version="layout-custom",
            valuation_model=ModelSnapshot(
                model_id="valuation_custom",
                config_name="config_custom",
                parameters=parameters,
            ),
            bidding_model=ModelSnapshot(
                model_id="bidding_named",
                config_name="named-profile-is-preserved",
                parameters=parameters,
            ),
        )
        named_config: RunConfig = config_variant(
            base.config,
            valuation_model_id="valuation_custom",
            valuation_config="config_custom",
            bidding_model_id="bidding_named",
        )
        config: RunConfig = replace(named_config, provenance=custom_provenance)
        record: GameRecord = replace(base, config=config)
        self.assertTrue(self.store.save_game(record).ok)
        loaded: GameRecord | None = self.store.get_game(record.game_id)
        self.assertEqual(loaded, expected_canonical(record))
        assert loaded is not None
        loaded_provenance: RunProvenance | None = loaded.config.provenance
        self.assertEqual(loaded_provenance, custom_provenance)
        assert loaded_provenance is not None
        self.assertEqual(
            loaded_provenance.valuation_model.parameters, parameters
        )
        self.assertEqual(
            loaded_provenance.bidding_model.config_name,
            "named-profile-is-preserved",
        )

        raw = self.raw()
        version: int = int(
            raw.execute(
                "SELECT catalog_schema_version FROM games WHERE game_id = ?",
                (record.game_id,),
            ).fetchone()[0]
        )
        self.assertEqual(version, 7)
        kinds: list[str] = [
            str(row["kind"])
            for row in raw.execute(
                "SELECT kind FROM game_model_parameters WHERE game_id = ? "
                "AND role = 'valuation' ORDER BY seq",
                (record.game_id,),
            ).fetchall()
        ]
        self.assertEqual(
            kinds,
            ["int", "int", "float", "float", "bool", "bool", "string", "string",
             "int_tuple", "int_tuple", "float_tuple", "float_tuple"],
        )
        item_rows: list[sqlite3.Row] = raw.execute(
            "SELECT int_value, float_value FROM game_model_parameter_items "
            "WHERE game_id = ? AND role = 'valuation' ORDER BY param_seq, seq",
            (record.game_id,),
        ).fetchall()
        self.assertEqual(len(item_rows), 6)
        self.assertEqual(
            [row["int_value"] for row in item_rows if row["int_value"] is not None],
            [-2, 0, 999_999_999],
        )
        self.assertEqual(
            [
                float.fromhex(row["float_value"])
                for row in item_rows
                if row["float_value"] is not None
            ],
            [0.0, -0.5, 1.25],
        )

    def test_absent_provenance_is_explicit_and_uses_catalog_constant(self) -> None:
        base: GameRecord = make_settled_record(game_id="game-no-provenance")
        config: RunConfig = replace(base.config, provenance=None)
        record: GameRecord = replace(base, config=config)
        self.assertTrue(self.store.save_game(record).ok)
        loaded: GameRecord | None = self.store.get_game(record.game_id)
        self.assertEqual(loaded, expected_canonical(record))
        assert loaded is not None
        self.assertIsNone(loaded.config.provenance)
        raw = self.raw()
        self.assertEqual(
            int(
                raw.execute(
                    "SELECT COUNT(*) FROM game_provenance WHERE game_id = ?",
                    (record.game_id,),
                ).fetchone()[0]
            ),
            0,
        )
        self.assertEqual(
            int(
                raw.execute(
                    "SELECT COUNT(*) FROM game_model_snapshots WHERE game_id = ?",
                    (record.game_id,),
                ).fetchone()[0]
            ),
            0,
        )
        version: int = int(
            raw.execute(
                "SELECT catalog_schema_version FROM games WHERE game_id = ?",
                (record.game_id,),
            ).fetchone()[0]
        )
        self.assertEqual(version, CATALOG_SCHEMA_VERSION)

    def test_extreme_and_random_floats_are_bit_exact_and_idempotent(self) -> None:
        base: GameRecord = make_settled_record(game_id="game-float-exact")
        provenance: RunProvenance | None = base.config.provenance
        assert provenance is not None
        special_values: list[float] = [
            -0.0,
            0.0,
            1.1666247479328575e-89,
            5e-324,
            2.2250738585072014e-308,
            1.7976931348623157e308,
            -1.7976931348623157e308,
            1.0,
            -1.25,
        ]
        rng: random.Random = random.Random(20261220)
        values: list[float] = list(special_values)
        while len(values) < 200:
            bits: int = rng.getrandbits(64)
            unpacked: float = struct.unpack("<d", struct.pack("<Q", bits))[0]
            if math.isfinite(unpacked):
                values.append(unpacked)
        parameters: tuple[ModelParameter, ...] = tuple(
            ModelParameter.from_float(f"f{index:03d}", value)
            for index, value in enumerate(values)
        )
        custom_provenance: RunProvenance = replace(
            provenance,
            valuation_model=ModelSnapshot(
                model_id="valuation_float",
                config_name="config_float",
                parameters=parameters,
            ),
        )
        float_config: RunConfig = config_variant(
            base.config,
            valuation_model_id="valuation_float",
            valuation_config="config_float",
        )
        config: RunConfig = replace(
            float_config,
            budget_rule=replace(
                base.config.budget_rule,
                budget_ratio=1.1666247479328575e-89,
            ),
            provenance=custom_provenance,
        )
        record: GameRecord = replace(base, config=config)
        self.assertTrue(self.store.save_game(record).ok)
        loaded: GameRecord | None = self.store.get_game(record.game_id)
        self.assertEqual(loaded, expected_canonical(record))
        assert loaded is not None
        assert loaded.config.provenance is not None
        loaded_parameters = loaded.config.provenance.valuation_model.parameters
        self.assertEqual(
            [parameter.float_value.hex() for parameter in loaded_parameters],
            [value.hex() for value in values],
        )
        self.assertEqual(loaded_parameters[0].float_value.hex(), "-0x0.0p+0")
        self.assertEqual(
            loaded.config.budget_rule.budget_ratio.hex(),
            (1.1666247479328575e-89).hex(),
        )
        raw = self.raw()
        raw_float_rows: list[sqlite3.Row] = raw.execute(
            "SELECT float_value FROM game_model_parameters WHERE game_id = ? "
            "AND role = 'valuation' ORDER BY seq",
            (record.game_id,),
        ).fetchall()
        self.assertEqual(len(raw_float_rows), len(values))
        for row, value in zip(raw_float_rows, values):
            self.assertIsInstance(row["float_value"], str)
            self.assertEqual(row["float_value"], value.hex())
        raw_ratio = raw.execute(
            "SELECT budget_ratio FROM game_config WHERE game_id = ?",
            (record.game_id,),
        ).fetchone()["budget_ratio"]
        self.assertIsInstance(raw_ratio, str)
        self.assertEqual(raw_ratio, (1.1666247479328575e-89).hex())

        # 原样重试必须是幂等成功，而不是被浮点漂移误判为异内容冲突。
        retry_result = self.store.save_game(record)
        self.assertTrue(retry_result.ok, retry_result.error)
        self.assertEqual(self.store.count_games(), 1)
        self.assertEqual(
            self.store.get_game(record.game_id), expected_canonical(record)
        )

    def test_out_of_range_model_integer_is_rejected_without_rows(self) -> None:
        base: GameRecord = make_settled_record(game_id="game-int-param-overflow")
        provenance: RunProvenance | None = base.config.provenance
        assert provenance is not None
        too_big: RunProvenance = replace(
            provenance,
            valuation_model=ModelSnapshot(
                model_id="valuation_int_test",
                config_name="config_int_test",
                parameters=(ModelParameter.from_int("too_big", MAX_SQLITE_INT + 1),),
            ),
        )
        int_config: RunConfig = config_variant(
            base.config,
            valuation_model_id="valuation_int_test",
            valuation_config="config_int_test",
        )
        record: GameRecord = replace(
            base,
            config=replace(int_config, provenance=too_big),
        )
        result = self.store.save_game(record)
        self.assertFalse(result.ok)
        self.assertIsNotNone(result.error)
        assert result.error is not None
        self.assertIn("64", result.error)
        self.assertEqual(self.store.count_games(), 0)
        raw = self.raw()
        self.assertEqual(
            int(
                raw.execute(
                    "SELECT COUNT(*) FROM game_model_parameters WHERE game_id = ?",
                    (record.game_id,),
                ).fetchone()[0]
            ),
            0,
        )

    def test_mismatched_or_missing_provenance_rows_fail_detail(self) -> None:
        record: GameRecord = make_settled_record(game_id="game-bad-provenance")
        self.assertTrue(self.store.save_game(record).ok)
        raw = self.raw()
        raw.execute(
            "UPDATE game_model_snapshots SET model_id = 'wrong-model' "
            "WHERE game_id = ? AND role = 'bidding'",
            (record.game_id,),
        )
        raw.commit()
        with self.assertRaises(StorageDataError):
            self.store.get_game(record.game_id)

        raw.execute(
            "UPDATE game_model_snapshots SET model_id = 'simple_linear' "
            "WHERE game_id = ? AND role = 'bidding'",
            (record.game_id,),
        )
        raw.execute(
            "DELETE FROM game_provenance WHERE game_id = ?", (record.game_id,)
        )
        raw.commit()
        with self.assertRaises(StorageDataError) as caught:
            self.store.get_game(record.game_id)
        self.assertIn("game_provenance", str(caught.exception))

    def test_corrupt_parameter_kind_or_extra_scalar_field_fails_detail(self) -> None:
        record: GameRecord = make_settled_record(game_id="game-bad-param")
        self.assertTrue(self.store.save_game(record).ok)
        raw = self.raw()
        raw.execute(
            "UPDATE game_model_parameters SET kind = 'not-a-kind' "
            "WHERE game_id = ? AND role = 'valuation' AND seq = 0",
            (record.game_id,),
        )
        raw.commit()
        with self.assertRaises(StorageDataError) as caught:
            self.store.get_game(record.game_id)
        self.assertIn("not-a-kind", str(caught.exception))


class ProvenanceContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config: RunConfig = make_rich_config()
        provenance: RunProvenance | None = self.config.provenance
        self.assertIsNotNone(provenance)
        assert provenance is not None
        self.provenance: RunProvenance = provenance

    def test_run_config_rejects_mismatched_model_ids_and_config_name(self) -> None:
        with self.assertRaises(ValueError):
            replace(self.config, valuation_model_id="other_valuation")
        with self.assertRaises(ValueError):
            replace(self.config, valuation_config="other_config")
        with self.assertRaises(ValueError):
            replace(self.config, bidding_model_id="other_bidding")
        with self.assertRaises(ValueError):
            replace(
                self.config,
                provenance=replace(
                    self.provenance,
                    bidding_model=replace(
                        self.provenance.bidding_model, config_name="named-impossible"
                    ),
                ),
            )
        self.assertIsNone(replace(self.config, provenance=None).provenance)

    def test_run_provenance_rejects_empty_or_wrong_fields(self) -> None:
        invalid_changes: tuple[dict[str, str | int | None], ...] = (
            {"app_version": ""},
            {"app_version": "   "},
            {"catalog_digest": ""},
            {"weights_digest": ""},
            {"calibration_version": ""},
            {"layout_version": ""},
            {"catalog_schema_version": 0},
            {"catalog_schema_version": -1},
            {"catalog_schema_version": True},
            {"valuation_model": None},
            {"bidding_model": None},
        )
        for changes in invalid_changes:
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    replace(self.provenance, **changes)

    def test_top_level_versions_must_match_valuation_snapshot(self) -> None:
        with self.assertRaises(ValueError):
            replace(
                self.config,
                provenance=replace(self.provenance, weights_digest="f" * 64),
            )
        with self.assertRaises(ValueError):
            replace(
                self.config,
                provenance=replace(
                    self.provenance, calibration_version="bogus-calibration"
                ),
            )
        missing_versions = tuple(
            parameter
            for parameter in self.provenance.valuation_model.parameters
            if parameter.name not in ("weights_digest", "calibration_version")
        )
        with self.assertRaises(ValueError):
            replace(
                self.config,
                provenance=replace(
                    self.provenance,
                    valuation_model=replace(
                        self.provenance.valuation_model,
                        parameters=missing_versions,
                    ),
                ),
            )
        wrong_kind_parameters = tuple(
            ModelParameter.from_int("weights_digest", 1)
            if parameter.name == "weights_digest"
            else parameter
            for parameter in self.provenance.valuation_model.parameters
        )
        with self.assertRaises(ValueError):
            replace(
                self.config,
                provenance=replace(
                    self.provenance,
                    valuation_model=replace(
                        self.provenance.valuation_model,
                        parameters=wrong_kind_parameters,
                    ),
                ),
            )

    def test_run_config_rejects_non_provenance_object(self) -> None:
        with self.assertRaises(ValueError):
            replace(self.config, provenance="not-provenance")


if __name__ == "__main__":
    unittest.main()
