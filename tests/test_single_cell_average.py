"""单格均价模型（Phase B）单元测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from nte_auction.common.debug import DebugTrace, trace_scope
from nte_auction.models.catalog import CatalogItem, CatalogView, ItemType, JsonCatalog, Quality
from nte_auction.models.geometry import GridPos, GridShape
from nte_auction.models.valuation.config import ConfigError
from nte_auction.models.valuation.contracts import (
    MAX_PRICE_ESTIMATE,
    MIN_PRICE_ESTIMATE,
    CellsAvg,
    EstimationModelInput,
    FieldBuff,
    GridItem,
    Reliability,
    TierAvg,
    TierCells,
    TierCount,
    TierSetCount,
    TierSum,
    TotalCells,
    TotalCount,
)
from nte_auction.models.valuation.single_cell_average import (
    SingleCellAverageModel,
    SingleCellAverageParameters,
    WeightError,
    WeightTable,
    analyze,
    detect_inferred_specials,
    normalize_infos,
    strip_specials,
)
from nte_auction.models.valuation.single_cell_average.pipeline import SingleCellAverageAnalysis
from nte_auction.models.valuation.single_cell_average.steps import resolve_total_cells


def _item(
    item_id: int,
    name: str,
    value: int,
    quality: Quality,
    rows: int,
    cols: int,
    item_type: ItemType = ItemType.ANTIQUE,
) -> CatalogItem:
    return CatalogItem(
        item_id=item_id,
        name=name,
        value=value,
        quality=quality,
        item_type=item_type,
        shape=GridShape(rows=rows, cols=cols),
    )


class _SyntheticCatalog:
    """测试用小型图鉴与观测构造。"""

    @staticmethod
    def core() -> tuple[JsonCatalog, WeightTable]:
        catalog: JsonCatalog = JsonCatalog(
            [
                _item(1, "蓝小件", 1000, Quality.BLUE, 2, 2),
                _item(2, "蓝大件", 3000, Quality.BLUE, 2, 2),
                _item(3, "白件", 100, Quality.WHITE, 1, 1, ItemType.FOOD),
                _item(4, "金件", 5000, Quality.GOLD, 1, 1, ItemType.GEM),
                _item(5, "红件", 10000, Quality.RED, 2, 2, ItemType.ANOMALY),
            ]
        )
        weights: WeightTable = WeightTable({})
        return catalog, weights

    @staticmethod
    def blue_only() -> tuple[JsonCatalog, WeightTable]:
        catalog: JsonCatalog = JsonCatalog(
            [
                _item(1, "蓝小件", 1000, Quality.BLUE, 2, 2),
                _item(2, "蓝大件", 3000, Quality.BLUE, 2, 2),
            ]
        )
        return catalog, WeightTable({})

    @staticmethod
    def blue_white() -> tuple[JsonCatalog, WeightTable]:
        catalog: JsonCatalog = JsonCatalog(
            [
                _item(1, "蓝小件", 1000, Quality.BLUE, 2, 2),
                _item(2, "蓝大件", 3000, Quality.BLUE, 2, 2),
                _item(3, "白件", 100, Quality.WHITE, 1, 1, ItemType.FOOD),
            ]
        )
        return catalog, WeightTable({})

    @staticmethod
    def blue_white_single() -> tuple[JsonCatalog, WeightTable]:
        catalog: JsonCatalog = JsonCatalog(
            [
                _item(1, "蓝件", 1000, Quality.BLUE, 2, 2),
                _item(2, "白件", 100, Quality.WHITE, 1, 1, ItemType.FOOD),
            ]
        )
        return catalog, WeightTable({})

    @staticmethod
    def nine_cells() -> tuple[JsonCatalog, WeightTable]:
        catalog: JsonCatalog = JsonCatalog(
            [
                _item(1, "九格蓝", 9000, Quality.BLUE, 3, 3),
                _item(2, "一格蓝", 100, Quality.BLUE, 1, 1),
            ]
        )
        return catalog, WeightTable({})

    @staticmethod
    def low_only() -> tuple[JsonCatalog, WeightTable]:
        catalog: JsonCatalog = JsonCatalog(
            [_item(1, "低价白", 99, Quality.WHITE, 1, 1, ItemType.FOOD)]
        )
        return catalog, WeightTable({})


class _RecordingCatalog(CatalogView):
    def __init__(self, inner: JsonCatalog) -> None:
        self._inner = inner
        self.calls: list[GridItem] = []

    def filter_collection(self, grid_item: GridItem) -> list[CatalogItem]:
        self.calls.append(grid_item)
        return self._inner.filter_collection(grid_item)


class WeightTableTest(unittest.TestCase):
    def test_parse_default_and_missing(self) -> None:
        table: WeightTable = WeightTable.from_text('{"1": 2.5, "2": 3}')
        self.assertEqual(table.get(1), 2.5)
        self.assertEqual(table.get(2), 3.0)
        self.assertEqual(table.get(999), 1.0)
        self.assertEqual(len(table), 2)

        default: WeightTable = WeightTable.load_default()
        self.assertEqual(len(default), 227)
        self.assertGreater(default.get(1), 0.0)
        self.assertEqual(default.get(99999), 1.0)

        with self.assertRaises(WeightError):
            WeightTable.from_text("{bad json")
        with self.assertRaises(WeightError):
            WeightTable.from_text('{"0": 1}')
        with self.assertRaises(WeightError):
            WeightTable.from_text('{"x": 1}')
        with self.assertRaises(WeightError):
            WeightTable.from_text('{"1": 0}')
        with self.assertRaises(WeightError):
            WeightTable.from_text('{"1": -1}')
        with self.assertRaises(WeightError):
            WeightTable.from_text('{"1": "2"}')
        with self.assertRaises(WeightError):
            WeightTable.from_text("[]")
        with self.assertRaises(WeightError):
            WeightTable({0: 1.0})
        with self.assertRaises(WeightError):
            WeightTable({1: 0.0})


class SpecialStrippingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.catalog: JsonCatalog = JsonCatalog.load_default()
        self.parameters: SingleCellAverageParameters = SingleCellAverageParameters()

    def test_known_id_thresholds_and_explicit_special(self) -> None:
        # 1 金锦鲤(价值阈值)、10 烟云盏(单格 50 万)、138 绝对是亲手钓的鱼(显式身份)
        # 42 条纹椰(金 3×4) 为普通项。
        grid: list[GridItem] = [
            GridItem(item_id=1, display=GridPos(0, 0)),
            GridItem(item_id=10, display=GridPos(0, 0)),
            GridItem(item_id=138, display=GridPos(0, 0)),
            GridItem(item_id=42, display=GridPos(0, 0)),
            GridItem(quality=Quality.BLUE, display=GridPos(0, 0)),
        ]
        normalized = normalize_infos([])
        result = strip_specials(
            grid, self.catalog, normalized, self.parameters, gold_doubled=False
        )
        special_ids: list[int] = [entry.catalog_item.item_id for entry in result.special_items]
        self.assertEqual(special_ids, [1, 10, 138])
        self.assertEqual(result.special_cells, 16 + 1 + 25)
        expected_value: int = 22_668_888 + 500_000 + 9_952
        self.assertEqual(result.special_value, expected_value)
        normal_ids: list[int] = [entry.item_id for entry in result.normal_grid]
        self.assertEqual(normal_ids, [42, 0])
        self.assertEqual(result.special_groups, ())

    def test_cells_avg_group_is_stripped_before_catalog_filter(self) -> None:
        recording: _RecordingCatalog = _RecordingCatalog(self.catalog)
        group_item: GridItem = GridItem(pos=GridPos(0, 0), shape=GridShape(3, 3))
        normal_item: GridItem = GridItem(quality=Quality.BLUE, display=GridPos(9, 9))
        normalized = normalize_infos([CellsAvg(cells=9, value=100_000, is_public=True)])
        result = strip_specials(
            [group_item, normal_item],
            recording,
            normalized,
            self.parameters,
            gold_doubled=False,
        )
        # 剥离阶段不应对无身份轮廓组/普通项调用图鉴筛选。
        self.assertEqual(recording.calls, [])
        self.assertEqual(result.normal_grid, (normal_item,))
        self.assertEqual(result.special_value, 100_000)
        self.assertEqual(result.special_cells, 9)
        self.assertEqual(len(result.special_groups), 1)
        group = result.special_groups[0]
        self.assertEqual(group.cells_per_item, 9)
        self.assertEqual(group.avg_value, 100_000)
        self.assertEqual(len(group.items), 1)

    def test_inferred_special_and_no_duplicate_when_observed(self) -> None:
        normalized = normalize_infos([CellsAvg(cells=9, value=300_000, is_public=True)])
        grid: list[GridItem] = [GridItem(pos=GridPos(0, 0), shape=GridShape(3, 3))]
        inference = detect_inferred_specials(
            grid, self.catalog, normalized, self.parameters, gold_doubled=False
        )
        self.assertEqual(len(inference.inferred_specials), 1)
        inferred = inference.inferred_specials[0]
        self.assertEqual(inferred.catalog_item.item_id, 3)
        self.assertEqual(inferred.value, 16_800_000)
        self.assertEqual(inferred.cells, 9)
        self.assertEqual(inference.value, 16_800_000)
        self.assertEqual(inference.cells, 9)

        observed_grid: list[GridItem] = [
            GridItem(item_id=3, display=GridPos(0, 0)),
            GridItem(pos=GridPos(0, 0), shape=GridShape(3, 3)),
        ]
        skipped = detect_inferred_specials(
            observed_grid,
            self.catalog,
            normalized,
            self.parameters,
            gold_doubled=False,
        )
        self.assertEqual(skipped.inferred_specials, ())
        self.assertEqual(skipped.value, 0)
        self.assertTrue(any("不重复计入" in note for note in skipped.notes))


class CorePipelineTest(unittest.TestCase):
    def test_manual_synthetic_steps_a_b_d_c_f1_f2(self) -> None:
        catalog, weights = _SyntheticCatalog.core()
        parameters: SingleCellAverageParameters = SingleCellAverageParameters()
        # 2×2 蓝色轮廓：候选 1/2 等权 => V=2000, S=4。
        model_input = EstimationModelInput(
            grid=[
                GridItem(
                    pos=GridPos(0, 0),
                    shape=GridShape(2, 2),
                    quality=Quality.BLUE,
                )
            ],
            round=1,
            infos=[TotalCells(n=20, is_public=True)],
        )
        analysis: SingleCellAverageAnalysis = analyze(
            model_input, catalog, weights, parameters
        )
        self.assertAlmostEqual(analysis.f1.a_n, 2000.0)
        self.assertAlmostEqual(analysis.f1.b_n, 4.0)
        self.assertEqual(analysis.d_estimate.total_cells, 20)
        self.assertTrue(analysis.d_estimate.published)
        self.assertAlmostEqual(analysis.f1.c_n, 16.0)
        self.assertAlmostEqual(analysis.f1.hidden_density, 500.0)
        self.assertAlmostEqual(analysis.f1.f1, 10_000.0)
        self.assertAlmostEqual(analysis.f2.value, 10_000.0)
        self.assertFalse(analysis.f1.fallback_used)
        self.assertFalse(analysis.f2.system_bound_applied)
        self.assertEqual(analysis.known_value, 0)
        self.assertFalse(analysis.contradictory)

        output = SingleCellAverageModel(
            catalog=catalog, weights=weights, parameters=parameters
        ).forward(model_input)
        self.assertAlmostEqual(float(output.distribution.mean), 10_000.0, delta=2.0)
        self.assertEqual(output.price_estimate, output.distribution.mean)
        self.assertIs(output.reliability, Reliability.OK)
        self.assertIn("A_N=2000.00", output.reason)
        self.assertIn("F1=10000.00", output.reason)
        self.assertIn("F2=10000.00", output.reason)

    def test_candidate_filter_by_item_type_and_value(self) -> None:
        catalog, weights = _SyntheticCatalog.core()
        parameters: SingleCellAverageParameters = SingleCellAverageParameters()
        type_input = EstimationModelInput(
            grid=[
                GridItem(
                    pos=GridPos(0, 0),
                    shape=GridShape(1, 1),
                    item_type=ItemType.GEM,
                )
            ],
            round=1,
            infos=[TotalCells(n=1, is_public=True)],
        )
        type_analysis = analyze(type_input, catalog, weights, parameters)
        self.assertAlmostEqual(type_analysis.f1.a_n, 5000.0)
        self.assertAlmostEqual(type_analysis.f1.b_n, 1.0)
        self.assertEqual(
            [c.item_id for c in type_analysis.normal_aggregate.observations[0].candidates],
            [4],
        )

        value_input = EstimationModelInput(
            grid=[
                GridItem(
                    pos=GridPos(0, 0),
                    shape=GridShape(2, 2),
                    value=1000,
                )
            ],
            round=1,
            infos=[TotalCells(n=4, is_public=True)],
        )
        value_analysis = analyze(value_input, catalog, weights, parameters)
        self.assertAlmostEqual(value_analysis.f1.a_n, 1000.0)
        self.assertAlmostEqual(value_analysis.f1.b_n, 4.0)

    def test_system_estimate_lower_bound(self) -> None:
        catalog, weights = _SyntheticCatalog.core()
        parameters: SingleCellAverageParameters = SingleCellAverageParameters()
        base_grid: list[GridItem] = [
            GridItem(
                pos=GridPos(0, 0),
                shape=GridShape(2, 2),
                quality=Quality.BLUE,
            )
        ]
        lifted_input = EstimationModelInput(
            grid=base_grid,
            round=1,
            infos=[TotalCells(n=20, is_public=True)],
            system_estimate=12_000,
        )
        lifted = analyze(lifted_input, catalog, weights, parameters)
        self.assertAlmostEqual(lifted.f2.hidden_value_before_bound, 10_000.0)
        self.assertAlmostEqual(lifted.f2.value, 12_000.0)
        self.assertTrue(lifted.f2.system_bound_applied)
        output = SingleCellAverageModel(
            catalog=catalog, weights=weights, parameters=parameters
        ).forward(lifted_input)
        self.assertAlmostEqual(float(output.distribution.mean), 12_000.0, delta=2.0)
        self.assertEqual(output.price_estimate, output.distribution.mean)

        unchanged_input = EstimationModelInput(
            grid=base_grid,
            round=1,
            infos=[TotalCells(n=20, is_public=True)],
            system_estimate=5_000,
        )
        unchanged = analyze(unchanged_input, catalog, weights, parameters)
        self.assertAlmostEqual(unchanged.f2.value, 10_000.0)
        self.assertFalse(unchanged.f2.system_bound_applied)

        zero_sentinel_input = EstimationModelInput(
            grid=base_grid,
            round=1,
            infos=[TotalCells(n=20, is_public=True)],
            system_estimate=0,
        )
        zero_sentinel = analyze(zero_sentinel_input, catalog, weights, parameters)
        self.assertAlmostEqual(zero_sentinel.f2.value, 10_000.0)
        self.assertFalse(zero_sentinel.f2.system_bound_applied)

    def test_b0_fallback_and_b_greater_than_d(self) -> None:
        catalog, weights = _SyntheticCatalog.core()
        parameters: SingleCellAverageParameters = SingleCellAverageParameters()
        empty_input = EstimationModelInput(grid=[], round=1)
        empty = analyze(empty_input, catalog, weights, parameters)
        self.assertTrue(empty.f1.fallback_used)
        self.assertEqual(empty.d_estimate.total_cells, 125)
        self.assertFalse(empty.d_estimate.published)
        expected_f1: float = empty.prior_stats.avg_value_per_cell * 125.0
        self.assertAlmostEqual(empty.f1.f1, expected_f1, places=4)

        over_input = EstimationModelInput(
            grid=[
                GridItem(
                    pos=GridPos(0, 0),
                    shape=GridShape(2, 2),
                    quality=Quality.BLUE,
                )
            ],
            round=1,
            infos=[TotalCells(n=2, is_public=True)],
        )
        over = analyze(over_input, catalog, weights, parameters)
        self.assertAlmostEqual(over.f1.b_n, 4.0)
        self.assertAlmostEqual(over.f1.c_n, 0.0)
        self.assertAlmostEqual(over.f1.f1, 2000.0)
        self.assertTrue(over.d_estimate.contradictory)
        self.assertTrue(over.contradictory)
        output = SingleCellAverageModel(
            catalog=catalog, weights=weights, parameters=parameters
        ).forward(over_input)
        self.assertIs(output.reliability, Reliability.CONTRADICTORY)

    def test_total_cells_uses_last_position_item_and_observed_floor(self) -> None:
        catalog, weights = _SyntheticCatalog.core()
        parameters: SingleCellAverageParameters = SingleCellAverageParameters()
        first: GridItem = GridItem(
            pos=GridPos(0, 0), shape=GridShape(2, 2), quality=Quality.BLUE
        )
        last: GridItem = GridItem(
            pos=GridPos(5, 0), shape=GridShape(2, 2), quality=Quality.BLUE
        )
        forward_input = EstimationModelInput(grid=[first, last], round=5)
        forward = analyze(forward_input, catalog, weights, parameters)
        # 末件中心行 = 5 + 2/2 = 6 → 60；已观测 8 格不抬高它。
        self.assertEqual(forward.d_estimate.total_cells, 60)
        self.assertFalse(forward.d_estimate.published)
        self.assertEqual(forward.d_estimate.observed_cells, 8.0)

        # 同一组观测换顺序，仍按位置锚点选 (5,0) 的 2×2 末件：中心行 6 → 60。
        reversed_input = EstimationModelInput(grid=[last, first], round=5)
        reversed_analysis = analyze(reversed_input, catalog, weights, parameters)
        self.assertEqual(reversed_analysis.d_estimate.total_cells, 60)

        # 估算值低于已观测格数时，内部 D 不得低于已观测下界。
        small_last: GridItem = GridItem(
            pos=GridPos(0, 0), shape=GridShape(1, 1), quality=Quality.WHITE
        )
        floor_input = EstimationModelInput(grid=[small_last], round=1)
        floor_result = resolve_total_cells(
            floor_input, normalize_infos([]), 50.0, 0, 0
        )
        self.assertEqual(floor_result.total_cells, 50)
        self.assertTrue(any("已观测格数" in note for note in floor_result.notes))

    def test_total_count_smaller_than_observed_is_contradictory(self) -> None:
        catalog, weights = _SyntheticCatalog.core()
        parameters: SingleCellAverageParameters = SingleCellAverageParameters()
        grid: list[GridItem] = [
            GridItem(pos=GridPos(0, 0), shape=GridShape(1, 1), quality=Quality.WHITE),
            GridItem(pos=GridPos(1, 0), shape=GridShape(1, 1), quality=Quality.WHITE),
        ]
        model_input = EstimationModelInput(
            grid=grid,
            round=1,
            infos=[TotalCount(n=1, is_public=True)],
        )
        analysis = analyze(model_input, catalog, weights, parameters)
        self.assertTrue(analysis.d_estimate.contradictory)
        self.assertTrue(analysis.contradictory)
        self.assertTrue(any("总件数" in note for note in analysis.notes))

    def test_gold_double(self) -> None:
        catalog, weights = _SyntheticCatalog.core()
        parameters: SingleCellAverageParameters = SingleCellAverageParameters()
        grid: list[GridItem] = [
            GridItem(
                pos=GridPos(0, 0),
                shape=GridShape(1, 1),
                quality=Quality.GOLD,
            )
        ]
        standard_input = EstimationModelInput(
            grid=grid,
            round=1,
            infos=[TotalCells(n=2, is_public=True)],
        )
        doubled_input = EstimationModelInput(
            grid=grid,
            round=1,
            infos=[TotalCells(n=2, is_public=True)],
            buff=FieldBuff.GOLD_DOUBLE,
        )
        standard = analyze(standard_input, catalog, weights, parameters)
        doubled = analyze(doubled_input, catalog, weights, parameters)
        self.assertAlmostEqual(standard.f1.a_n, 5000.0)
        self.assertAlmostEqual(doubled.f1.a_n, 10_000.0)
        self.assertAlmostEqual(standard.f2.value, 10_000.0)
        self.assertAlmostEqual(doubled.f2.value, 20_000.0)

        known_standard = SingleCellAverageModel(
            catalog=catalog, weights=weights, parameters=parameters
        ).forward(
            EstimationModelInput(
                grid=[GridItem(item_id=4, display=GridPos(0, 0))],
                round=1,
                infos=[TotalCells(n=1, is_public=True)],
            )
        )
        known_doubled = SingleCellAverageModel(
            catalog=catalog, weights=weights, parameters=parameters
        ).forward(
            EstimationModelInput(
                grid=[GridItem(item_id=4, display=GridPos(0, 0))],
                round=1,
                infos=[TotalCells(n=1, is_public=True)],
                buff=FieldBuff.GOLD_DOUBLE,
            )
        )
        self.assertEqual(known_standard.known_value, 5000)
        self.assertEqual(known_doubled.known_value, 10_000)

        # 情报中金色金额已是翻倍后口径，模型不再二次乘 2。
        tier_sum_input = EstimationModelInput(
            grid=grid,
            round=1,
            infos=[
                TotalCells(n=3, is_public=True),
                TierSum(quality=Quality.GOLD, value=15_000, is_public=True),
            ],
            buff=FieldBuff.GOLD_DOUBLE,
        )
        tier_sum_analysis = analyze(
            tier_sum_input, catalog, weights, parameters
        )
        self.assertAlmostEqual(
            tier_sum_analysis.observed_stats.all_value[Quality.GOLD], 10_000.0
        )
        self.assertAlmostEqual(
            tier_sum_analysis.f2.hidden_value_by_quality[Quality.GOLD], 5000.0
        )


class InfoCorrectionTest(unittest.TestCase):
    def test_tier_sum(self) -> None:
        catalog, weights = _SyntheticCatalog.blue_only()
        parameters: SingleCellAverageParameters = SingleCellAverageParameters()
        model_input = EstimationModelInput(
            grid=[
                GridItem(
                    pos=GridPos(0, 0),
                    shape=GridShape(2, 2),
                    quality=Quality.BLUE,
                )
            ],
            round=1,
            infos=[
                TotalCells(n=20, is_public=True),
                TierSum(quality=Quality.BLUE, value=12_000, is_public=True),
            ],
        )
        analysis = analyze(model_input, catalog, weights, parameters)
        self.assertAlmostEqual(analysis.f1.a_n, 2000.0)
        self.assertAlmostEqual(analysis.f2.hidden_value_by_quality[Quality.BLUE], 10_000.0)
        self.assertAlmostEqual(analysis.f2.value, 12_000.0)
        self.assertFalse(analysis.contradictory)

    def test_tier_avg_with_and_without_count(self) -> None:
        catalog, weights = _SyntheticCatalog.blue_only()
        parameters: SingleCellAverageParameters = SingleCellAverageParameters()
        grid: list[GridItem] = [
            GridItem(
                pos=GridPos(0, 0),
                shape=GridShape(2, 2),
                quality=Quality.BLUE,
            )
        ]
        avg_input = EstimationModelInput(
            grid=grid,
            round=1,
            infos=[
                TotalCells(n=20, is_public=True),
                TierAvg(quality=Quality.BLUE, value=4000, is_public=True),
            ],
        )
        avg_analysis = analyze(avg_input, catalog, weights, parameters)
        # 隐藏 16 格 / 平均 4 格一件 = 4 件 × 4000
        self.assertAlmostEqual(
            avg_analysis.f2.hidden_value_by_quality[Quality.BLUE], 16_000.0
        )
        self.assertAlmostEqual(avg_analysis.f2.value, 18_000.0)

        count_avg_input = EstimationModelInput(
            grid=grid,
            round=1,
            infos=[
                TotalCells(n=20, is_public=True),
                TierCount(quality=Quality.BLUE, n=5, is_public=True),
                TierAvg(quality=Quality.BLUE, value=4000, is_public=True),
            ],
        )
        count_avg_analysis = analyze(count_avg_input, catalog, weights, parameters)
        self.assertAlmostEqual(
            count_avg_analysis.f2.hidden_value_by_quality[Quality.BLUE], 18_000.0
        )
        self.assertAlmostEqual(count_avg_analysis.f2.value, 20_000.0)

    def test_tier_cells_uses_quality_density(self) -> None:
        catalog, weights = _SyntheticCatalog.blue_white()
        parameters: SingleCellAverageParameters = SingleCellAverageParameters()
        model_input = EstimationModelInput(
            grid=[
                GridItem(
                    pos=GridPos(0, 0),
                    shape=GridShape(2, 2),
                    quality=Quality.BLUE,
                ),
                GridItem(
                    pos=GridPos(0, 2),
                    shape=GridShape(1, 1),
                    quality=Quality.WHITE,
                ),
            ],
            round=1,
            infos=[
                TotalCells(n=20, is_public=True),
                TierCells(quality=Quality.BLUE, n=8, is_public=True),
            ],
        )
        analysis = analyze(model_input, catalog, weights, parameters)
        # 蓝色总 8 格，已观测 4 格 ⇒ 隐藏 4 格，按蓝色观测密度 2000/4=500。
        self.assertAlmostEqual(analysis.f2.hidden_cells_by_quality[Quality.BLUE], 4.0)
        self.assertAlmostEqual(
            analysis.f2.hidden_value_by_quality[Quality.BLUE], 2000.0
        )
        self.assertTrue(any("TierCells" in item for item in analysis.f2.corrections))

    def test_tier_set_count_distributes_group_counts(self) -> None:
        catalog, weights = _SyntheticCatalog.blue_white_single()
        parameters: SingleCellAverageParameters = SingleCellAverageParameters()
        model_input = EstimationModelInput(
            grid=[
                GridItem(
                    pos=GridPos(0, 0),
                    shape=GridShape(2, 2),
                    quality=Quality.BLUE,
                )
            ],
            round=1,
            infos=[
                TotalCells(n=20, is_public=True),
                TierSetCount(
                    qualities=(Quality.BLUE, Quality.WHITE), n=5, is_public=True
                ),
            ],
        )
        analysis = analyze(model_input, catalog, weights, parameters)
        # 已观测蓝 1 件；组合总 5 件 ⇒ 隐藏 4 件；蓝/白先验权重质量相等 ⇒ 各 2 件。
        self.assertAlmostEqual(analysis.f2.hidden_cells_by_quality[Quality.BLUE], 8.0)
        self.assertAlmostEqual(analysis.f2.hidden_cells_by_quality[Quality.WHITE], 2.0)
        self.assertEqual(
            sum(analysis.f2.hidden_cells_by_quality.values()), analysis.f1.c_n
        )
        self.assertTrue(any("TierSetCount" in item for item in analysis.f2.corrections))

    def test_cells_avg_hidden_layer(self) -> None:
        catalog, weights = _SyntheticCatalog.nine_cells()
        parameters: SingleCellAverageParameters = SingleCellAverageParameters()
        model_input = EstimationModelInput(
            grid=[
                GridItem(
                    pos=GridPos(0, 0),
                    shape=GridShape(1, 1),
                    quality=Quality.BLUE,
                )
            ],
            round=1,
            infos=[
                TotalCells(n=20, is_public=True),
                CellsAvg(cells=9, value=90_000, is_public=True),
            ],
        )
        analysis = analyze(model_input, catalog, weights, parameters)
        # 全局密度 100；隐藏 19 格中按先验 90% 格数属 9 格层（17.1 格），
        # 该层按 90000/9=10000 每格修正。
        expected_hidden: float = 19.0 * 100.0 + 17.1 * (10_000.0 - 100.0)
        self.assertAlmostEqual(
            analysis.f2.hidden_value_by_quality[Quality.BLUE], expected_hidden
        )
        self.assertAlmostEqual(analysis.f2.value, 100.0 + expected_hidden)
        self.assertTrue(any("CellsAvg(9)" in item for item in analysis.f2.corrections))

    def test_cells_avg_group_and_inferred_special_in_f2(self) -> None:
        catalog: JsonCatalog = JsonCatalog.load_default()
        weights: WeightTable = WeightTable.load_default()
        parameters: SingleCellAverageParameters = SingleCellAverageParameters()
        model_input = EstimationModelInput(
            grid=[GridItem(pos=GridPos(0, 0), shape=GridShape(3, 3))],
            round=1,
            infos=[
                TotalCells(n=30, is_public=True),
                CellsAvg(cells=9, value=300_000, is_public=True),
            ],
        )
        analysis = analyze(model_input, catalog, weights, parameters)
        self.assertEqual(analysis.special_stripping.special_value, 300_000)
        self.assertEqual(analysis.special_stripping.special_cells, 9)
        self.assertEqual(analysis.inference.value, 16_800_000)
        self.assertEqual(analysis.f1.inferred_cells, 9)
        self.assertAlmostEqual(analysis.f1.c_n, 12.0)
        self.assertGreater(analysis.f2.value, 16_800_000.0)

    def test_contradictory_tier_sum_is_clamped_and_recorded(self) -> None:
        catalog, weights = _SyntheticCatalog.blue_only()
        parameters: SingleCellAverageParameters = SingleCellAverageParameters()
        model_input = EstimationModelInput(
            grid=[
                GridItem(
                    pos=GridPos(0, 0),
                    shape=GridShape(2, 2),
                    quality=Quality.BLUE,
                )
            ],
            round=1,
            infos=[
                TotalCells(n=20, is_public=True),
                TierSum(quality=Quality.BLUE, value=1000, is_public=True),
            ],
        )
        analysis = analyze(model_input, catalog, weights, parameters)
        self.assertAlmostEqual(analysis.f2.hidden_value_by_quality[Quality.BLUE], 0.0)
        self.assertTrue(analysis.f2.contradictory)
        self.assertTrue(analysis.contradictory)
        self.assertTrue(any("TierSum" in note for note in analysis.f2.notes))
        self.assertAlmostEqual(analysis.f2.value, 2000.0)

    def test_info_normalization_conflict_uses_first_and_records(self) -> None:
        normalized = normalize_infos(
            [
                TotalCells(n=100, is_public=True),
                TotalCells(n=120, is_public=True),
            ]
        )
        self.assertTrue(normalized.contradictory)
        self.assertIsNotNone(normalized.total_cells)
        if normalized.total_cells is not None:
            self.assertEqual(normalized.total_cells.n, 100)
        self.assertTrue(normalized.notes)


class DistributionAndModelTest(unittest.TestCase):
    def test_distribution_is_deterministic_and_config_switch_keeps_same_distribution(self) -> None:
        catalog, weights = _SyntheticCatalog.core()
        parameters: SingleCellAverageParameters = SingleCellAverageParameters()
        model = SingleCellAverageModel(
            catalog=catalog, weights=weights, parameters=parameters
        )
        model_input = EstimationModelInput(
            grid=[
                GridItem(
                    pos=GridPos(0, 0),
                    shape=GridShape(2, 2),
                    quality=Quality.BLUE,
                )
            ],
            round=1,
            infos=[TotalCells(n=20, is_public=True)],
        )
        standard = model.forward(model_input)
        again = model.forward(model_input)
        self.assertEqual(standard, again)
        model.config_apply("conservative")
        conservative = model.forward(model_input)
        self.assertEqual(conservative.distribution, standard.distribution)
        self.assertEqual(conservative.config_name, "conservative")
        self.assertEqual(
            conservative.price_estimate,
            max(
                MIN_PRICE_ESTIMATE,
                min(MAX_PRICE_ESTIMATE, conservative.distribution.p25),
            ),
        )
        model.config_apply("aggressive")
        aggressive = model.forward(model_input)
        self.assertEqual(aggressive.distribution, standard.distribution)
        self.assertEqual(
            aggressive.price_estimate,
            max(
                MIN_PRICE_ESTIMATE,
                min(MAX_PRICE_ESTIMATE, aggressive.distribution.p75),
            ),
        )

    def test_output_clamps_high_and_low(self) -> None:
        real_catalog: JsonCatalog = JsonCatalog.load_default()
        real_weights: WeightTable = WeightTable.load_default()
        high_model = SingleCellAverageModel(
            catalog=real_catalog, weights=real_weights
        )
        high_input = EstimationModelInput(
            grid=[
                GridItem(item_id=1, display=GridPos(0, 0)),
                GridItem(item_id=1, display=GridPos(1, 0)),
                GridItem(item_id=1, display=GridPos(24, 0)),
            ],
            round=1,
        )
        high = high_model.forward(high_input)
        self.assertEqual(high.price_estimate, MAX_PRICE_ESTIMATE)
        self.assertEqual(high.known_value, 3 * 22_668_888)
        self.assertGreater(high.distribution.mean, high.known_value)
        self.assertEqual(
            high.unknown_expected_value, high.distribution.mean - high.known_value
        )

        low_catalog, low_weights = _SyntheticCatalog.low_only()
        low_model = SingleCellAverageModel(
            catalog=low_catalog, weights=low_weights
        )
        low_input = EstimationModelInput(
            grid=[
                GridItem(
                    pos=GridPos(0, 0),
                    shape=GridShape(1, 1),
                    quality=Quality.WHITE,
                )
            ],
            round=1,
            infos=[TotalCells(n=1, is_public=True)],
        )
        low = low_model.forward(low_input)
        self.assertEqual(low.distribution.mean, 99)
        self.assertEqual(low.price_estimate, MIN_PRICE_ESTIMATE)

    def test_default_model_construction(self) -> None:
        model: SingleCellAverageModel = SingleCellAverageModel()
        self.assertEqual(
            model.config_list(), ["aggressive", "conservative", "standard"]
        )
        current = model.current_config()
        self.assertIsNotNone(current)
        if current is not None:
            self.assertEqual(current.name, "standard")
        output = model.forward(EstimationModelInput(grid=[], round=1))
        self.assertIs(output.reliability, Reliability.OK)
        self.assertEqual(output.config_name, "standard")
        self.assertGreater(output.price_estimate, MIN_PRICE_ESTIMATE)

    def test_empty_config_dir_raises(self) -> None:
        catalog, weights = _SyntheticCatalog.core()
        with tempfile.TemporaryDirectory() as tmp:
            model = SingleCellAverageModel(
                catalog=catalog, weights=weights, config_dir=Path(tmp)
            )
            self.assertEqual(model.config_list(), [])
            with self.assertRaises(ConfigError):
                model.forward(EstimationModelInput(grid=[], round=1))
            with self.assertRaises(ConfigError):
                model.config_apply("standard")

    def test_missing_candidate_is_contradictory_not_crash(self) -> None:
        catalog, weights = _SyntheticCatalog.core()
        model = SingleCellAverageModel(catalog=catalog, weights=weights)
        output = model.forward(
            EstimationModelInput(
                grid=[GridItem(item_id=999, display=GridPos(0, 0))],
                round=1,
                infos=[TotalCells(n=10, is_public=True)],
            )
        )
        self.assertIs(output.reliability, Reliability.CONTRADICTORY)
        self.assertEqual(output.known_value, 0)

    def test_debug_trace_records_steps(self) -> None:
        catalog, weights = _SyntheticCatalog.core()
        model = SingleCellAverageModel(catalog=catalog, weights=weights)
        with tempfile.TemporaryDirectory() as tmp:
            trace_path: Path = Path(tmp) / "trace.jsonl"
            trace: DebugTrace = DebugTrace(name="sca", jsonl_path=trace_path)
            with trace_scope(trace):
                model.forward(
                    EstimationModelInput(
                        grid=[
                            GridItem(
                                pos=GridPos(0, 0),
                                shape=GridShape(2, 2),
                                quality=Quality.BLUE,
                            )
                        ],
                        round=2,
                        infos=[TotalCells(n=20, is_public=True)],
                    )
                )
            categories: list[str] = [event.category for event in trace.events]
            self.assertIn("valuation.sca.special_strip", categories)
            self.assertIn("valuation.sca.normal", categories)
            self.assertIn("valuation.sca.total_cells", categories)
            self.assertIn("valuation.sca.f1", categories)
            self.assertIn("valuation.sca.f2", categories)
            self.assertIn("valuation.sca.distribution", categories)
            lines: list[str] = trace_path.read_text(encoding="utf-8").splitlines()
            self.assertGreaterEqual(len(lines), 7)
            found_f1: bool = False
            for line in lines:
                payload: dict[str, str] = json.loads(line)
                if payload["category"] != "valuation.sca.f1":
                    continue
                data_payload: dict[str, str] = json.loads(payload["data"])
                self.assertAlmostEqual(float(data_payload["f1"]), 10_000.0)
                found_f1 = True
            self.assertTrue(found_f1)


if __name__ == "__main__":
    unittest.main()
