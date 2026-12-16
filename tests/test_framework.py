"""新模型框架测试：共用图鉴、契约、配置、日志与调试轨迹。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from nte_auction.common.debug import DebugTrace, TraceLevel, current_trace, trace_scope
from nte_auction.common.log import configure_logging, get_logger
from nte_auction.models.catalog import CatalogError, ItemType, JsonCatalog, Quality
from nte_auction.models.geometry import GridPos, GridShape
from nte_auction.models.valuation.config import (
    ConfigError,
    PointEstimator,
    parse_valuation_config,
)
from nte_auction.models.valuation.contracts import (
    Collection,
    FieldBuff,
    MIN_PRICE_ESTIMATE,
    NteAuctionModelInput,
    NteAuctionModelOutput,
    Reliability,
    TierCount,
    TotalCells,
    TotalCount,
    UNKNOWN_DISPLAY,
    UNKNOWN_ITEM_ID,
    UNKNOWN_POS,
    UNKNOWN_SHAPE_SIZE,
    UNKNOWN_SYSTEM_ESTIMATE,
    ValueDistribution,
)
from nte_auction.models.valuation.model import (
    NteAuctionModel,
    PlaceholderValuationModel,
)


class CatalogTest(unittest.TestCase):
    def test_default_catalog(self) -> None:
        catalog: JsonCatalog = JsonCatalog.load_default()
        self.assertEqual(len(catalog), 227)
        first = catalog.get(1)
        self.assertEqual(first.name, "金锦鲤雕像")
        self.assertEqual(first.value, 22_668_888)
        self.assertIs(first.quality, Quality.RED)
        self.assertIs(first.item_type, ItemType.ANOMALY)
        self.assertEqual(first.cells, 16)
        items = catalog.all_items()
        ids: list[int] = [item.item_id for item in items]
        self.assertEqual(len(set(ids)), 227)
        self.assertEqual(ids, list(range(1, 228)))
        self.assertIsNotNone(catalog.find_by_name("大饼"))
        self.assertIsNone(catalog.find_by_name("不存在的藏品"))
        with self.assertRaises(KeyError):
            catalog.get(999999)

    def test_value_lookup_returns_unique_first_match(self) -> None:
        catalog: JsonCatalog = JsonCatalog.load_default()
        first = catalog.find_by_value(29977)
        self.assertIsNotNone(first)
        matches = [item for item in catalog.all_items() if item.value == 29977]
        self.assertEqual(len(matches), 2)
        assert first is not None
        self.assertEqual(first.item_id, matches[0].item_id)
        gold = catalog.find_by_value(22668888)
        self.assertIsNotNone(gold)
        assert gold is not None
        self.assertEqual(gold.item_id, 1)
        self.assertIsNone(catalog.find_by_value(123456789))


class ContractsTest(unittest.TestCase):
    def test_flat_collection_defaults_and_states(self) -> None:
        marker = Collection(color=Quality.BLUE, display_x=3, display_y=4)
        self.assertEqual(marker.id, UNKNOWN_ITEM_ID)
        self.assertEqual(marker.pos_x, UNKNOWN_POS)
        self.assertEqual(marker.shape_x, UNKNOWN_SHAPE_SIZE)

        value_marker = Collection(id=31, display_x=0, display_y=0)
        self.assertEqual(value_marker.id, 31)
        self.assertEqual(value_marker.display_x, 0)

        outlined = Collection(pos_x=0, pos_y=0, shape_x=3, shape_y=4)
        self.assertEqual(outlined.pos_x, 0)
        self.assertEqual(outlined.shape_y, 4)
        self.assertEqual(outlined.display_x, UNKNOWN_DISPLAY)

        with self.assertRaises(ValueError):
            Collection(
                pos_x=0, pos_y=0, shape_x=1, shape_y=1, display_x=0, display_y=0
            )
        with self.assertRaises(ValueError):
            Collection()
        with self.assertRaises(ValueError):
            Collection(pos_x=24, pos_y=0, shape_x=2, shape_y=1)
        with self.assertRaises(ValueError):
            Collection(display_x=0, display_y=0)
        with self.assertRaises(ValueError):
            Collection(color=Quality.BLUE, display_x=0, display_y=UNKNOWN_DISPLAY)
        with self.assertRaises(ValueError):
            GridPos(row=25, col=0)
        with self.assertRaises(ValueError):
            GridShape(rows=6, cols=1)

    def test_info_observations(self) -> None:
        count = TotalCount(n=37, is_public=True)
        self.assertTrue(count.is_public)
        cells = TotalCells(n=142, is_public=False)
        self.assertFalse(cells.is_public)
        with self.assertRaises(ValueError):
            TierCount(quality=Quality.UNKNOWN, n=3, is_public=True)
        with self.assertRaises(ValueError):
            TotalCells(n=251, is_public=True)
        empty_input = NteAuctionModelInput(grid=[])
        self.assertEqual(empty_input.system_estimate, UNKNOWN_SYSTEM_ESTIMATE)
        self.assertEqual(empty_input.buff, FieldBuff.STANDARD)

    def test_output_validation(self) -> None:
        dist = ValueDistribution(mean=10, p10=1, p25=2, p50=3, p75=4, p90=5)
        out = NteAuctionModelOutput(
            price_estimate=MIN_PRICE_ESTIMATE,
            grid_total_estimate=100,
            distribution=dist,
            point_method="mean",
            config_name="standard",
            known_value=3,
            unknown_expected_value=7,
            reliability=Reliability.OK,
            reason="test",
        )
        self.assertEqual(out.price_estimate, MIN_PRICE_ESTIMATE)
        with self.assertRaises(ValueError):
            NteAuctionModelOutput(
                price_estimate=50_000_001,
                grid_total_estimate=100,
                distribution=dist,
                point_method="mean",
                config_name="standard",
                known_value=0,
                unknown_expected_value=0,
                reliability=Reliability.OK,
            )
        with self.assertRaises(ValueError):
            ValueDistribution(mean=1, p10=5, p25=4, p50=3, p75=2, p90=1)


class ConfigTest(unittest.TestCase):
    def test_parse_and_validate(self) -> None:
        text: str = json.dumps(
            {
                "schema_version": 1,
                "name": "test",
                "display_name": "测试",
                "description": "测试配置",
                "report": {"point_estimator": "quantile", "quantile": 0.25},
                "bounds": {
                    "min_estimate": MIN_PRICE_ESTIMATE,
                    "max_estimate": 50_000_000,
                },
                "prior": {"calibration_version": "pending_data"},
            }
        )
        cfg = parse_valuation_config(text, source="inline")
        self.assertEqual(cfg.name, "test")
        self.assertIs(cfg.report.point_estimator, PointEstimator.QUANTILE)
        self.assertEqual(cfg.report.quantile, 0.25)
        with self.assertRaises(ConfigError):
            parse_valuation_config("{bad json")
        with self.assertRaises(ConfigError):
            parse_valuation_config(
                json.dumps(
                    {
                        "schema_version": 1,
                        "name": "x",
                        "display_name": "x",
                        "description": "x",
                        "report": {"point_estimator": "nope", "quantile": 0.5},
                        "bounds": {"min_estimate": 1, "max_estimate": 100},
                        "prior": {"calibration_version": "x"},
                    }
                )
            )

    def test_builtin_configs_and_missing_dir(self) -> None:
        model = PlaceholderValuationModel()
        self.assertEqual(model.config_list(), ["aggressive", "conservative", "standard"])
        current = model.current_config()
        self.assertIsNotNone(current)
        assert current is not None
        self.assertEqual(current.name, "standard")
        with tempfile.TemporaryDirectory() as tmp:
            empty_model = PlaceholderValuationModel(config_dir=Path(tmp))
            self.assertEqual(empty_model.config_list(), [])
            with self.assertRaises(ConfigError):
                empty_model.forward(NteAuctionModelInput(grid=[]))
            with self.assertRaises(ConfigError):
                empty_model.config_apply("standard")


class ModelFrameworkTest(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog: JsonCatalog = JsonCatalog.load_default()

    def test_placeholder_model_pipeline_and_configs(self) -> None:
        model = PlaceholderValuationModel(catalog=self.catalog)
        self.assertIsInstance(model, NteAuctionModel)
        gold_item = self.catalog.find_by_name("条纹椰")
        self.assertIsNotNone(gold_item)
        assert gold_item is not None
        self.assertIs(gold_item.quality, Quality.GOLD)
        model_input = NteAuctionModelInput(
            grid=[
                Collection(
                    id=gold_item.item_id,
                    pos_x=0,
                    pos_y=0,
                    shape_x=gold_item.shape.rows,
                    shape_y=gold_item.shape.cols,
                ),
                Collection(
                    color=Quality.BLUE,
                    display_x=8,
                    display_y=0,
                ),
            ],
            infos=[TotalCells(n=142, is_public=True)],
            buff=FieldBuff.GOLD_DOUBLE,
            system_estimate=100_000,
        )
        standard = model.forward(model_input)
        self.assertIs(standard.reliability, Reliability.NOT_IMPLEMENTED)
        self.assertEqual(standard.grid_total_estimate, 142)
        self.assertEqual(standard.known_value, gold_item.value * 2)
        self.assertEqual(standard.price_estimate, standard.known_value)
        self.assertEqual(standard.config_name, "standard")
        self.assertEqual(standard.point_method, "mean")

        model.config_apply("conservative")
        conservative = model.forward(model_input)
        self.assertEqual(conservative.config_name, "conservative")
        self.assertEqual(conservative.price_estimate, conservative.distribution.p10)
        self.assertEqual(conservative.distribution, standard.distribution)
        self.assertTrue(conservative.point_method.startswith("quantile"))
        with self.assertRaises(ConfigError):
            model.config_apply("does_not_exist")

    def test_grid_total_without_publication(self) -> None:
        model = PlaceholderValuationModel(catalog=self.catalog)
        out = model.forward(NteAuctionModelInput(grid=[]))
        self.assertEqual(out.grid_total_estimate, 0)
        self.assertEqual(out.price_estimate, MIN_PRICE_ESTIMATE)
        self.assertEqual(out.known_value, 0)

    def test_debug_trace_and_jsonl(self) -> None:
        model = PlaceholderValuationModel(catalog=self.catalog)
        with tempfile.TemporaryDirectory() as tmp:
            trace_path: Path = Path(tmp) / "trace.jsonl"
            trace = DebugTrace(name="test", jsonl_path=trace_path)
            self.assertIsNone(current_trace())
            with trace_scope(trace):
                self.assertIs(current_trace(), trace)
                out = model.forward(NteAuctionModelInput(grid=[]))
                model.config_apply("aggressive")
                self.assertEqual(out.config_name, "standard")
            self.assertIsNone(current_trace())
            categories: list[str] = [event.category for event in trace.events]
            self.assertIn("valuation.forward.start", categories)
            self.assertIn("valuation.forward.finish", categories)
            self.assertIn("model.config.apply", categories)
            lines: list[str] = trace_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 3)
            payload = json.loads(lines[0])
            self.assertEqual(payload["category"], "valuation.forward.start")
            self.assertIn("data", payload)

    def test_disabled_trace_and_logging(self) -> None:
        disabled = DebugTrace(name="off", enabled=False)
        disabled.emit("category", "ignored", level=TraceLevel.INFO)
        self.assertEqual(disabled.events, ())
        with tempfile.TemporaryDirectory() as tmp:
            log_path: Path = Path(tmp) / "app.log"
            configure_logging(level="DEBUG", log_file=log_path)
            get_logger("framework.test").debug("hello framework")
            text: str = log_path.read_text(encoding="utf-8")
            self.assertIn("hello framework", text)
            json_path: Path = Path(tmp) / "app.jsonl"
            configure_logging(level="INFO", log_file=json_path, json_lines=True)
            get_logger("framework.test").info("json line")
            lines: list[str] = json_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 1)
            payload = json.loads(lines[0])
            self.assertEqual(payload["message"], "json line")
            self.assertEqual(payload["level"], "INFO")


if __name__ == "__main__":
    unittest.main()
