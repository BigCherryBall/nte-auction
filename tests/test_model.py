"""图鉴/刷新模型/观测/信念层的基础测试（用小型手工图鉴）。"""

import random
import unittest

from nte_auction.auction.belief import BeliefState
from nte_auction.auction.catalog import Catalog, Item
from nte_auction.auction.match import MatchContext
from nte_auction.auction.observations import QualityCell, TierCount, TotalCount
from nte_auction.auction.spawn import SpawnModel
from nte_auction.auction.warehouse import PlacedItem, Warehouse


def mk(name: str, value: int, quality: str, shape: tuple[int, int]) -> Item:
    return Item(name, value, quality, "测试", shape, shape[0] * shape[1])


class ModelTest(unittest.TestCase):
    def setUp(self):
        self.items = [
            mk("白块", 100, "白色", (1, 1)),
            mk("绿块", 200, "绿色", (1, 2)),
            mk("红块", 5000, "红色", (2, 2)),
            mk("大白", 150, "白色", (2, 2)),
        ]
        self.cat = Catalog(self.items)

    def test_tier_conditioned_spawn(self):
        spawn = SpawnModel(self.cat, n_range=(10, 10))
        drawn = spawn.sample_ordered(random.Random(0), tier_counts={"红色": 2})
        self.assertEqual(len(drawn), 10)
        self.assertEqual(sum(1 for d in drawn if d.quality == "红色"), 2)

    def test_spawn_rejects_impossible(self):
        spawn = SpawnModel(self.cat, n_range=(3, 3))
        with self.assertRaises(ValueError):
            spawn.sample_ordered(random.Random(0), tier_counts={"红色": 5})

    def test_group_conditioned_spawn(self):
        """达芙蒂尔式"组合计件数"条件采样（紫金红合计 → 泛化为任意组）。"""
        spawn = SpawnModel(self.cat, n_range=(10, 10))
        drawn = spawn.sample_ordered(
            random.Random(0), group_counts={("白色", "绿色"): 4})
        self.assertEqual(len(drawn), 10)
        self.assertEqual(sum(1 for d in drawn if d.quality in ("白色", "绿色")), 4)

    def test_quality_cell(self):
        wh = Warehouse([PlacedItem(mk("红", 5000, "红色", (2, 2)), 3, 4)])
        self.assertEqual(QualityCell(3, 5, "红色").weight(wh), 1.0)  # 内部格
        self.assertEqual(QualityCell(3, 5, "金色").weight(wh), 0.0)  # 品质不符
        self.assertEqual(QualityCell(9, 9, "红色").weight(wh), 0.0)  # 区域外

    def test_counts(self):
        wh = Warehouse([
            PlacedItem(mk("白", 100, "白色", (1, 1)), 0, 0),
            PlacedItem(mk("绿", 200, "绿色", (1, 2)), 0, 1),
        ])
        self.assertEqual(TierCount("白色", 1).weight(wh), 1.0)
        self.assertEqual(TierCount("白色", 2).weight(wh), 0.0)
        self.assertEqual(TotalCount(2).weight(wh), 1.0)
        self.assertEqual(TotalCount(3).weight(wh), 0.0)

    def test_belief_smoke(self):
        """信念层：条件生成 + 观测筛选；存活粒子全部满足观测。"""
        spawn = SpawnModel(self.cat, n_range=(8, 8))
        belief = BeliefState(spawn, MatchContext(), 150, random.Random(2),
                             tier_counts={"红色": 2})
        health = belief.apply([TierCount("红色", 2)])
        self.assertGreater(health, 0.0)
        self.assertFalse(belief.degraded)
        self.assertGreater(belief.size, 0)
        for p in belief.particles:
            self.assertEqual(p.count_of("红色"), 2)
        self.assertGreaterEqual(belief.summary().p50, 0)

    def test_total_cells_conditioning(self):
        """总格数条件采样：生成的仓库精确满足格数和（不靠硬筛）。"""
        spawn = SpawnModel(self.cat, n_range=(6, 10))
        wh = Warehouse.generate(spawn, random.Random(3), total_cells=12)
        self.assertEqual(wh.skipped, 0)
        self.assertEqual(wh.total_cells, 12)

    def test_tier_cells_conditioning(self):
        """二维条件采样：总格数 + 某品质格数 同时精确满足。"""
        spawn = SpawnModel(self.cat, n_range=(6, 10))
        wh = Warehouse.generate(spawn, random.Random(4), total_cells=12,
                                tier_cells={"红色": 4})
        self.assertEqual(wh.skipped, 0)
        self.assertEqual(wh.total_cells, 12)
        self.assertEqual(sum(p.item.cells for p in wh.placed if p.item.quality == "红色"), 4)


if __name__ == "__main__":
    unittest.main()
