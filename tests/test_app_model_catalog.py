"""P6 模型目录、资源摘要与 RunProvenance 装配测试。"""

from __future__ import annotations

import re
import unittest
from dataclasses import replace
from datetime import datetime

from nte_auction.agent.layout import CALIBRATION_VERSION
from nte_auction.app.assembly import (
    ModelAssembly,
    assemble_models,
    catalog_digest_sha256,
    snapshot_string_parameter,
)
from nte_auction.app.budget import special_budget_items
from nte_auction.app.ids import new_run_id
from nte_auction.app.model_catalog import (
    BIDDING_MODEL_ID,
    VALUATION_MODEL_ID,
    ModelCatalog,
    ModelCatalogError,
)
from nte_auction.app.version import APP_VERSION
from nte_auction.models.bidding.simple_linear import SimpleLinearSettings
from nte_auction.models.catalog import JsonCatalog
from nte_auction.models.snapshot import (
    ModelParameter,
    ModelSnapshot,
    ParameterKind,
)

_HEX64: re.Pattern[str] = re.compile(r"^[0-9a-f]{64}$")


def _parameter(snapshot: ModelSnapshot, name: str) -> ModelParameter:
    for parameter in snapshot.parameters:
        if parameter.name == name:
            return parameter
    raise AssertionError(f"缺少参数 {name}")


class ModelCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = ModelCatalog.load_default()

    def test_default_catalog_only_contains_known_models_and_configs(self) -> None:
        catalog: ModelCatalog = self.catalog
        self.assertEqual(len(catalog.valuation_models), 1)
        valuation = catalog.valuation_models[0]
        self.assertEqual(valuation.model_id, VALUATION_MODEL_ID)
        self.assertTrue(valuation.display_name)
        self.assertIn("均值", valuation.description)
        self.assertEqual(
            [option.name for option in valuation.configs],
            ["standard", "conservative", "aggressive"],
        )
        self.assertEqual(valuation.default_config_name, "standard")
        self.assertTrue(valuation.configs[0].is_default)
        self.assertFalse(valuation.configs[1].is_default)
        for option in valuation.configs:
            self.assertTrue(option.display_name)
            self.assertTrue(option.description)
            self.assertEqual(option.config.name, option.name)

        self.assertEqual(len(catalog.bidding_models), 1)
        bidding = catalog.bidding_models[0]
        self.assertEqual(bidding.model_id, BIDDING_MODEL_ID)
        self.assertTrue(bidding.display_name)
        self.assertIn("预算", bidding.description)
        self.assertIsInstance(bidding.default_settings, SimpleLinearSettings)
        self.assertEqual(bidding.default_settings.exit_small_grid_max, 100)

    def test_lookups_and_unknown_values(self) -> None:
        catalog: ModelCatalog = self.catalog
        self.assertEqual(
            catalog.valuation_model(VALUATION_MODEL_ID).model_id,
            VALUATION_MODEL_ID,
        )
        self.assertEqual(
            catalog.valuation_config(VALUATION_MODEL_ID, "conservative").name,
            "conservative",
        )
        self.assertEqual(
            catalog.bidding_model(BIDDING_MODEL_ID).model_id, BIDDING_MODEL_ID
        )
        with self.assertRaises(ModelCatalogError):
            catalog.valuation_model("unknown")
        with self.assertRaises(ModelCatalogError):
            catalog.valuation_config(VALUATION_MODEL_ID, "missing")
        with self.assertRaises(ModelCatalogError):
            catalog.bidding_model("missing")
        with self.assertRaises(ModelCatalogError):
            catalog.build_valuation_model(VALUATION_MODEL_ID, "missing")
        with self.assertRaises(ModelCatalogError):
            catalog.build_bidding_model("missing", SimpleLinearSettings())

    def test_build_valuation_model_matches_selected_config_and_catalog_weights(self) -> None:
        catalog: ModelCatalog = self.catalog
        standard = catalog.build_valuation_model(
            VALUATION_MODEL_ID, "standard"
        )
        conservative = catalog.build_valuation_model(
            VALUATION_MODEL_ID, "conservative"
        )
        standard_snapshot: ModelSnapshot = standard.config_snapshot()
        conservative_snapshot: ModelSnapshot = conservative.config_snapshot()
        self.assertEqual(standard_snapshot.model_id, VALUATION_MODEL_ID)
        self.assertEqual(standard_snapshot.config_name, "standard")
        self.assertEqual(conservative_snapshot.config_name, "conservative")
        self.assertEqual(
            snapshot_string_parameter(standard_snapshot, "weights_digest"),
            catalog.weights.digest_sha256(),
        )
        self.assertEqual(
            _parameter(standard_snapshot, "report_quantile").float_value, 0.5
        )
        self.assertEqual(
            _parameter(conservative_snapshot, "report_quantile").float_value, 0.25
        )
        self.assertEqual(
            _parameter(standard_snapshot, "calibration_version").string_value,
            catalog.valuation_config(VALUATION_MODEL_ID, "standard")
            .config.prior.calibration_version,
        )

    def test_build_bidding_model_uses_actual_custom_settings(self) -> None:
        settings: SimpleLinearSettings = replace(
            self.catalog.bidding_models[0].default_settings,
            exit_small_grid_max=123,
            exit_unknown_ratio=0.25,
            trend_weight=2.5,
        )
        model = self.catalog.build_bidding_model(BIDDING_MODEL_ID, settings)
        snapshot: ModelSnapshot = model.config_snapshot()
        self.assertEqual(snapshot.model_id, BIDDING_MODEL_ID)
        self.assertEqual(snapshot.config_name, "")
        self.assertEqual(_parameter(snapshot, "exit_small_grid_max").int_value, 123)
        self.assertEqual(
            _parameter(snapshot, "exit_unknown_ratio").float_value, 0.25
        )
        self.assertEqual(_parameter(snapshot, "trend_weight").float_value, 2.5)
        self.assertEqual(len(snapshot.parameters), 11)

    def test_special_budget_items_are_the_confirmed_six(self) -> None:
        items = special_budget_items(self.catalog.catalog)
        self.assertEqual([item.item_id for item in items], [4, 7, 1, 2, 3, 5])
        self.assertEqual(
            [item.name for item in items],
            [
                "碧波天垂",
                "「永恒之心」",
                "金锦鲤雕像",
                "Pendragon模型",
                "夜光杯",
                "翠刃",
            ],
        )
        self.assertEqual(
            [item.maximum for item in items],
            [30_000_000, 3_000_000, 10_000_000, 10_000_000, 10_000_000, 10_000_000],
        )
        self.assertEqual(items[0].label, "碧波天垂（#4）")
        self.assertEqual(items[1].label, "「永恒之心」（#7）")

    def test_special_budget_items_reject_missing_catalog_item(self) -> None:
        partial = JsonCatalog(
            items=tuple(
                item for item in self.catalog.catalog.items if item.item_id != 4
            )
        )
        with self.assertRaises(ValueError):
            special_budget_items(partial)

    def test_catalog_digest_is_canonical_and_content_sensitive(self) -> None:
        base: JsonCatalog = self.catalog.catalog
        digest: str = catalog_digest_sha256(base)
        self.assertRegex(digest, _HEX64)
        self.assertEqual(digest, catalog_digest_sha256(base))
        reversed_catalog = JsonCatalog(items=tuple(reversed(base.items)))
        self.assertEqual(catalog_digest_sha256(reversed_catalog), digest)

        first = base.items[0]
        renamed_items = tuple(
            replace(item, name=f"{item.name}·改") if item.item_id == first.item_id else item
            for item in base.items
        )
        self.assertNotEqual(
            catalog_digest_sha256(JsonCatalog(items=renamed_items)), digest
        )
        repriced_items = tuple(
            replace(item, value=item.value + 1)
            if item.item_id == first.item_id
            else item
            for item in base.items
        )
        self.assertNotEqual(
            catalog_digest_sha256(JsonCatalog(items=repriced_items)), digest
        )

    def test_catalog_items_property_is_read_only_tuple(self) -> None:
        items = self.catalog.catalog.items
        self.assertIsInstance(items, tuple)
        self.assertEqual(len(items), 227)
        self.assertEqual(len({item.item_id for item in items}), len(items))


class AssemblyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.catalog = ModelCatalog.load_default()

    def _assemble(
        self,
        *,
        valuation_config: str = "standard",
        app_version: str = APP_VERSION,
        layout_version: str = CALIBRATION_VERSION,
        bidding_model_id: str = BIDDING_MODEL_ID,
    ) -> ModelAssembly:
        settings: SimpleLinearSettings = replace(
            self.catalog.bidding_models[0].default_settings,
            exit_street_premium=500_000,
            first_raise_ratio=0.07,
        )
        return assemble_models(
            self.catalog,
            valuation_model_id=VALUATION_MODEL_ID,
            valuation_config=valuation_config,
            bidding_model_id=bidding_model_id,
            bidding_settings=settings,
            app_version=app_version,
            layout_version=layout_version,
        )

    def test_assembly_provenance_is_consistent_with_actual_models(self) -> None:
        assembly = self._assemble()
        provenance = assembly.provenance
        self.assertEqual(provenance.app_version, APP_VERSION)
        self.assertEqual(
            provenance.catalog_schema_version, self.catalog.catalog.schema_version
        )
        self.assertEqual(
            provenance.catalog_digest,
            catalog_digest_sha256(self.catalog.catalog),
        )
        self.assertEqual(
            provenance.weights_digest, self.catalog.weights.digest_sha256()
        )
        self.assertEqual(provenance.layout_version, CALIBRATION_VERSION)
        self.assertEqual(
            provenance.valuation_model,
            assembly.valuation_model.config_snapshot(),
        )
        self.assertEqual(
            provenance.bidding_model,
            assembly.bidding_model.config_snapshot(),
        )
        self.assertEqual(provenance.valuation_model.model_id, VALUATION_MODEL_ID)
        self.assertEqual(provenance.valuation_model.config_name, "standard")
        self.assertEqual(provenance.bidding_model.model_id, BIDDING_MODEL_ID)
        self.assertEqual(provenance.bidding_model.config_name, "")
        self.assertEqual(
            snapshot_string_parameter(
                provenance.valuation_model, "weights_digest"
            ),
            provenance.weights_digest,
        )
        self.assertEqual(
            snapshot_string_parameter(
                provenance.valuation_model, "calibration_version"
            ),
            provenance.calibration_version,
        )

    def test_assembly_reflects_custom_bidding_settings(self) -> None:
        assembly = self._assemble()
        snapshot: ModelSnapshot = assembly.provenance.bidding_model
        self.assertEqual(
            _parameter(snapshot, "first_raise_ratio").float_value, 0.07
        )
        self.assertEqual(
            _parameter(snapshot, "exit_street_premium").int_value, 500_000
        )
        self.assertEqual(len(snapshot.parameters), 11)

    def test_assembly_can_select_other_valuation_config_and_override_versions(self) -> None:
        assembly = self._assemble(
            valuation_config="aggressive",
            app_version="9.9.9-test",
            layout_version="layout-test",
        )
        self.assertEqual(
            assembly.provenance.valuation_model.config_name, "aggressive"
        )
        self.assertEqual(
            _parameter(
                assembly.provenance.valuation_model, "report_quantile"
            ).float_value,
            0.75,
        )
        self.assertEqual(assembly.provenance.app_version, "9.9.9-test")
        self.assertEqual(assembly.provenance.layout_version, "layout-test")

    def test_assembly_rejects_bad_inputs(self) -> None:
        with self.assertRaises(ModelCatalogError):
            self._assemble(valuation_config="missing")
        with self.assertRaises(ModelCatalogError):
            self._assemble(bidding_model_id="missing")

    def test_snapshot_string_parameter_errors(self) -> None:
        snapshot = ModelSnapshot(
            model_id="m",
            parameters=(
                ModelParameter.from_int("int_param", 1),
                ModelParameter.from_string("text", "ok"),
            ),
        )
        self.assertEqual(snapshot_string_parameter(snapshot, "text"), "ok")
        with self.assertRaises(ValueError):
            snapshot_string_parameter(snapshot, "missing")
        with self.assertRaises(ValueError):
            snapshot_string_parameter(snapshot, "int_param")


class RunIdTests(unittest.TestCase):
    def test_new_run_id_is_readable_unique_and_uses_injected_time(self) -> None:
        first: str = new_run_id(datetime(2026, 12, 20, 12, 34, 56))
        second: str = new_run_id(datetime(2026, 12, 20, 12, 34, 56))
        self.assertRegex(
            first, r"^run-20261220-123456-[0-9a-f]{8}$"
        )
        self.assertRegex(second, r"^run-20261220-123456-[0-9a-f]{8}$")
        self.assertNotEqual(first, second)

    def test_new_run_id_uses_current_time_when_not_injected(self) -> None:
        first: str = new_run_id()
        self.assertRegex(first, r"^run-\d{8}-\d{6}-[0-9a-f]{8}$")


if __name__ == "__main__":
    unittest.main()
