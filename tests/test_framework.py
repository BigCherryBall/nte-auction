"""新模型框架测试：图鉴对象池、契约、配置、日志与调试轨迹。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from nte_auction.common.debug import DebugTrace, TraceLevel, current_trace, trace_scope
from nte_auction.common.log import configure_logging, get_logger
from nte_auction.models.catalog import CatalogError, CatalogItem, ItemType, JsonCatalog, Quality
from nte_auction.models.geometry import ALL_GRID_SHAPES, GridPos, GridShape
from nte_auction.models.total_cells import estimate_total_cells, select_last_grid_item
from nte_auction.models.valuation.config import (
    ConfigError,
    PointEstimator,
    parse_valuation_config,
)
from nte_auction.models.valuation.contracts import (
    MAX_ROUND,
    MIN_PRICE_ESTIMATE,
    MIN_ROUND,
    UNKNOWN_ITEM_ID,
    UNKNOWN_SYSTEM_ESTIMATE,
    UNKNOWN_VALUE,
    EstimationModelInput,
    EstimationModelOutput,
    FieldBuff,
    GridItem,
    Reliability,
    TierCount,
    TotalCells,
    TotalCount,
    ValueDistribution,
)
from nte_auction.models.valuation.model import (
    EstimationModel,
    PlaceholderEstimationModel,
)


class CatalogTest(unittest.TestCase):
    def test_default_catalog_object_pool_and_filter(self) -> None:
        catalog: JsonCatalog = JsonCatalog.load_default()
        marker_display = GridPos(0, 0)
        first_candidates: list[CatalogItem] = catalog.filter_collection(
            GridItem(item_id=1, display=marker_display)
        )
        self.assertEqual(len(first_candidates), 1)
        first = first_candidates[0]
        self.assertEqual(first.item_id, 1)
        self.assertEqual(first.name, "金锦鲤雕像")
        self.assertEqual(first.value, 22_668_888)
        self.assertIs(first.quality, Quality.RED)
        self.assertIs(first.item_type, ItemType.ANOMALY)
        self.assertEqual(first.shape, GridShape(rows=4, cols=4))
        self.assertEqual(first.cells, 16)

        # 品质筛选覆盖全部 227 件；同一对象多次筛选返回池中同一引用。
        all_items: list[CatalogItem] = []
        for quality in (
            Quality.WHITE,
            Quality.GREEN,
            Quality.BLUE,
            Quality.PURPLE,
            Quality.GOLD,
            Quality.RED,
        ):
            all_items.extend(
                catalog.filter_collection(
                    GridItem(quality=quality, display=marker_display)
                )
            )
        ids: list[int] = [item.item_id for item in all_items]
        self.assertEqual(len(all_items), 227)
        self.assertEqual(len(set(ids)), 227)
        self.assertEqual(set(ids), set(range(1, 228)))

        again = catalog.filter_collection(GridItem(item_id=1, display=marker_display))
        self.assertIs(again[0], first)
        red_first = next(item for item in all_items if item.item_id == 1)
        self.assertIs(red_first, first)

        # 不存在 / 不匹配返回空列表。
        self.assertEqual(
            catalog.filter_collection(GridItem(item_id=999999, display=marker_display)),
            [],
        )
        self.assertEqual(
            catalog.filter_collection(GridItem(value=123456789, display=marker_display)),
            [],
        )

        # 重复价值返回全部候选（按图鉴顺序），不再取第一个匹配。
        duplicate_value_matches: list[CatalogItem] = catalog.filter_collection(
            GridItem(value=29977, display=marker_display)
        )
        self.assertEqual([item.item_id for item in duplicate_value_matches], [35, 36])
        combined = catalog.filter_collection(
            GridItem(
                pos=GridPos(0, 0),
                shape=GridShape(rows=1, cols=3),
                value=29977,
            )
        )
        self.assertEqual([item.item_id for item in combined], [36])

        # 对外不再提供 find_by_value 等分散查询接口。
        self.assertFalse(hasattr(catalog, "find_by_value"))
        self.assertFalse(hasattr(catalog, "get"))
        self.assertFalse(hasattr(catalog, "find_by_name"))
        self.assertFalse(hasattr(catalog, "all_items"))

    def test_custom_catalog_duplicate_id_rejected(self) -> None:
        catalog = JsonCatalog.load_default()
        item = catalog.filter_collection(GridItem(item_id=1, display=GridPos(0, 0)))[0]
        with self.assertRaises(CatalogError):
            JsonCatalog([item, item])


class ContractsTest(unittest.TestCase):
    def test_grid_item_types_and_states(self) -> None:
        marker = GridItem(quality=Quality.BLUE, display=GridPos(3, 4))
        self.assertEqual(marker.item_id, UNKNOWN_ITEM_ID)
        self.assertEqual(marker.value, UNKNOWN_VALUE)
        self.assertIs(marker.quality, Quality.BLUE)
        self.assertIsNone(marker.pos)
        self.assertIsNone(marker.shape)
        self.assertEqual(marker.display, GridPos(3, 4))

        value_marker = GridItem(value=29977, display=GridPos(0, 0))
        self.assertEqual(value_marker.value, 29977)

        id_marker = GridItem(item_id=31, display=GridPos(0, 0))
        self.assertEqual(id_marker.item_id, 31)

        outlined = GridItem(
            pos=GridPos(0, 0),
            shape=GridShape(rows=3, cols=4),
            item_id=42,
        )
        self.assertEqual(outlined.shape.cols, 4)
        self.assertIsNone(outlined.display)

        with self.assertRaises(ValueError):
            GridItem()
        with self.assertRaises(ValueError):
            GridItem(display=GridPos(0, 0))
        with self.assertRaises(ValueError):
            GridItem(quality=Quality.BLUE)
        with self.assertRaises(ValueError):
            GridItem(
                pos=GridPos(0, 0),
                shape=GridShape(rows=1, cols=1),
                display=GridPos(0, 0),
            )
        with self.assertRaises(ValueError):
            GridItem(pos=GridPos(0, 0))
        with self.assertRaises(ValueError):
            GridItem(shape=GridShape(rows=1, cols=1))
        with self.assertRaises(ValueError):
            GridItem(
                pos=GridPos(24, 0),
                shape=GridShape(rows=2, cols=1),
            )
        with self.assertRaises(ValueError):
            GridItem(value=-1, display=GridPos(0, 0))
        with self.assertRaises(ValueError):
            GridItem(
                pos=GridPos(0, 9),
                shape=GridShape(rows=1, cols=2),
            )
        with self.assertRaises(ValueError):
            GridPos(row=25, col=0)
        with self.assertRaises(ValueError):
            GridPos(row=0, col=10)
        with self.assertRaises(ValueError):
            GridShape(rows=6, cols=1)
        with self.assertRaises(ValueError):
            GridShape(rows=0, cols=1)
        self.assertEqual(GridShape(rows=3, cols=4).cells, 12)

    def test_info_observations_and_input(self) -> None:
        count = TotalCount(n=37, is_public=True)
        self.assertTrue(count.is_public)
        cells = TotalCells(n=142, is_public=False)
        self.assertFalse(cells.is_public)
        with self.assertRaises(ValueError):
            TierCount(quality=Quality.UNKNOWN, n=3, is_public=True)
        with self.assertRaises(ValueError):
            TotalCells(n=251, is_public=True)

        empty_input = EstimationModelInput(grid=[], round=MIN_ROUND)
        self.assertEqual(empty_input.system_estimate, UNKNOWN_SYSTEM_ESTIMATE)
        self.assertEqual(UNKNOWN_SYSTEM_ESTIMATE, 0)
        self.assertIs(empty_input.buff, FieldBuff.STANDARD)
        for round_no in range(MIN_ROUND, MAX_ROUND + 1):
            model_input = EstimationModelInput(grid=[], round=round_no)
            self.assertEqual(model_input.round, round_no)
        with self.assertRaises(ValueError):
            EstimationModelInput(grid=[], round=MIN_ROUND - 1)
        with self.assertRaises(ValueError):
            EstimationModelInput(grid=[], round=MAX_ROUND + 1)
        with self.assertRaises(ValueError):
            EstimationModelInput(grid=[], round=MIN_ROUND, system_estimate=-1)

    def test_output_validation(self) -> None:
        dist = ValueDistribution(mean=10, p10=1, p25=2, p50=3, p75=4, p90=5)
        out = EstimationModelOutput(
            price_estimate=MIN_PRICE_ESTIMATE,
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
            EstimationModelOutput(
                price_estimate=50_000_001,
                distribution=dist,
                point_method="mean",
                config_name="standard",
                known_value=0,
                unknown_expected_value=0,
                reliability=Reliability.OK,
            )
        with self.assertRaises(ValueError):
            ValueDistribution(mean=1, p10=5, p25=4, p50=3, p75=2, p90=1)


class TotalCellsEstimateTest(unittest.TestCase):
    def test_centroid_formula_and_default(self) -> None:
        self.assertEqual(estimate_total_cells(None), 125)

        one_cell: GridItem = GridItem(
            pos=GridPos(0, 0), shape=GridShape(rows=1, cols=1)
        )
        self.assertEqual(estimate_total_cells(one_cell), 5)

        five_by_five: GridItem = GridItem(
            pos=GridPos(0, 0), shape=GridShape(rows=5, cols=5)
        )
        self.assertEqual(estimate_total_cells(five_by_five), 25)

        display_only: GridItem = GridItem(
            quality=Quality.BLUE, display=GridPos(row=0, col=0)
        )
        self.assertEqual(estimate_total_cells(display_only), 5)
        self.assertEqual(
            estimate_total_cells(
                GridItem(quality=Quality.RED, display=GridPos(row=24, col=0))
            ),
            245,
        )
        bottom_five_by_five: GridItem = GridItem(
            pos=GridPos(row=20, col=0), shape=GridShape(rows=5, cols=5)
        )
        self.assertEqual(estimate_total_cells(bottom_five_by_five), 225)

    def test_full_shape_universe_has_25(self) -> None:
        self.assertEqual(len(ALL_GRID_SHAPES), 25)
        self.assertEqual(len(set(ALL_GRID_SHAPES)), 25)
        self.assertEqual(
            {shape.rows for shape in ALL_GRID_SHAPES},
            set(range(1, 6)),
        )
        self.assertEqual(
            {shape.cols for shape in ALL_GRID_SHAPES},
            set(range(1, 6)),
        )

        catalog: JsonCatalog = JsonCatalog.load_default()
        catalog_shapes: set[GridShape] = {
            shape
            for shape in ALL_GRID_SHAPES
            if catalog.filter_collection(
                GridItem(pos=GridPos(0, 0), shape=shape)
            )
        }
        self.assertEqual(len(catalog_shapes), 20)
        self.assertTrue(catalog_shapes.issubset(set(ALL_GRID_SHAPES)))
        self.assertIn(GridShape(rows=3, cols=5), set(ALL_GRID_SHAPES))
        self.assertNotIn(GridShape(rows=3, cols=5), catalog_shapes)

    def test_select_last_item_uses_anchor_not_list_order(self) -> None:
        early: GridItem = GridItem(
            pos=GridPos(0, 0), shape=GridShape(rows=2, cols=2)
        )
        late: GridItem = GridItem(
            pos=GridPos(5, 0), shape=GridShape(rows=2, cols=2)
        )
        display_late: GridItem = GridItem(
            quality=Quality.BLUE, display=GridPos(4, 0)
        )
        self.assertIsNone(select_last_grid_item([]))
        self.assertIs(select_last_grid_item([late, early]), late)
        self.assertIs(select_last_grid_item([display_late, early, late]), late)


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
        model = PlaceholderEstimationModel()
        self.assertEqual(model.config_list(), ["aggressive", "conservative", "standard"])
        current = model.current_config()
        self.assertIsNotNone(current)
        assert current is not None
        self.assertEqual(current.name, "standard")
        with tempfile.TemporaryDirectory() as tmp:
            empty_model = PlaceholderEstimationModel(config_dir=Path(tmp))
            self.assertEqual(empty_model.config_list(), [])
            with self.assertRaises(ConfigError):
                empty_model.forward(EstimationModelInput(grid=[], round=1))
            with self.assertRaises(ConfigError):
                empty_model.config_apply("standard")


class ModelFrameworkTest(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog: JsonCatalog = JsonCatalog.load_default()

    def test_placeholder_model_pipeline_and_configs(self) -> None:
        model = PlaceholderEstimationModel(catalog=self.catalog)
        self.assertIsInstance(model, EstimationModel)
        gold_candidates = self.catalog.filter_collection(
            GridItem(item_id=42, display=GridPos(0, 0))
        )
        self.assertEqual(len(gold_candidates), 1)
        gold_item = gold_candidates[0]
        self.assertEqual(gold_item.name, "条纹椰")
        self.assertIs(gold_item.quality, Quality.GOLD)

        model_input = EstimationModelInput(
            grid=[
                GridItem(
                    item_id=gold_item.item_id,
                    pos=GridPos(0, 0),
                    shape=gold_item.shape,
                ),
                GridItem(
                    quality=Quality.BLUE,
                    display=GridPos(8, 0),
                ),
            ],
            round=1,
            infos=[TotalCells(n=142, is_public=True)],
            buff=FieldBuff.GOLD_DOUBLE,
            system_estimate=100_000,
        )
        standard = model.forward(model_input)
        self.assertIs(standard.reliability, Reliability.NOT_IMPLEMENTED)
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

    def test_empty_grid_output(self) -> None:
        model = PlaceholderEstimationModel(catalog=self.catalog)
        out = model.forward(EstimationModelInput(grid=[], round=1))
        self.assertEqual(out.price_estimate, MIN_PRICE_ESTIMATE)
        self.assertEqual(out.known_value, 0)

    def test_debug_trace_and_jsonl(self) -> None:
        model = PlaceholderEstimationModel(catalog=self.catalog)
        with tempfile.TemporaryDirectory() as tmp:
            trace_path: Path = Path(tmp) / "trace.jsonl"
            trace = DebugTrace(name="test", jsonl_path=trace_path)
            self.assertIsNone(current_trace())
            with trace_scope(trace):
                self.assertIs(current_trace(), trace)
                out = model.forward(EstimationModelInput(grid=[], round=2))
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
            data_payload: dict[str, str] = json.loads(payload["data"])
            self.assertEqual(data_payload["round"], "2")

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
            # 关闭仍指向临时目录的文件 handler，避免 Windows 上退出临时目录时文件被占用。
            configure_logging(level="INFO")


if __name__ == "__main__":
    unittest.main()
