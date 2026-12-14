# -*- coding: utf-8 -*-
"""感知层（眼睛）与编排层的单元测试：**不需要游戏、不需要截图、不需要 OCR**。

覆盖：物品名映射 / 网格合并语义 / 观测映射 / 情报映射 / 自检估价 / HUD 文本解析 /
分辨率无关的坐标换算 / 出价面板按键提示。
"""

from __future__ import annotations

import unittest

from nte_auction.auction.observations import (
    CellsAvgValue, ItemIdentity, OutlineItem, QualityCell, TierAvgValue, TierCells,
    TierCount, TierSetCount, TotalCells, TotalCount, ValueSum,
)
from nte_auction.perception import layout
from nte_auction.perception.catalog_link import ItemLink, link
from nte_auction.perception.frame_grid import (
    ITEM, MARKER, OUTLINE, UNKNOWN, FrameGrid, RegionView,
)
from nte_auction.perception.hud import (
    parse_condition, parse_crate, parse_intel, parse_money, parse_money_grouped,
    parse_round, parse_slot,
)
from nte_auction.perception.observe import facts_to_observations, intel_to_observations
from nte_auction.perception.selfcheck import estimate_from_regions, reconcile


class TestCatalogLink(unittest.TestCase):
    def test_all_227_mapped(self):
        L = link()
        self.assertEqual(len(L.by_dafu_name), 227)
        # 反向唯一：一件藏品只能被一个达芙名占用
        self.assertEqual(len({it.name for it in L.by_dafu_name.values()}), 227)

    def test_shape_orientation(self):
        """达芙的 "WxH" = （列, 行），必须转成图鉴的 (行, 列)。"""
        L = link()
        item = next(it for it in L.catalog.items if it.shape == (5, 5))
        dafu = next(d for d in L.dafu if d["name"] in L.by_dafu_name
                    and L.by_dafu_name[d["name"]].name == item.name)
        self.assertEqual((dafu["h"], dafu["w"]), item.shape)

    def test_min_value_index(self):
        L = link()
        # 该品质该形状的最低价 = 手工扫一遍图鉴
        want = min(it.value for it in L.catalog.items
                   if it.quality == "紫色" and it.shape == (2, 3))
        self.assertEqual(L.min_value("紫色", 2, 3), want)
        # 只给形状 → 跨品质最低
        want2 = min(it.value for it in L.catalog.items if it.shape == (1, 1))
        self.assertEqual(L.min_value(None, 1, 1), want2)
        # 只给品质 → 该品质最低
        want3 = min(it.value for it in L.catalog.items if it.quality == "金色")
        self.assertEqual(L.min_value("金色", None, None), want3)


class TestFrameGrid(unittest.TestCase):
    def test_marker_upgrades_to_identity(self):
        g = FrameGrid()
        g.merge([RegionView(3, 4, 1, 1, quality="紫色", size_known=False)])
        self.assertEqual(g.cell_state()[3][4], MARKER)
        facts = g.new_facts()
        self.assertEqual(facts, [("qc", 3, 4, "紫色")])
        # 后来揭盲成 4×4 的大件：旧彩格被替换（重叠且新信息更强）
        g.merge([RegionView(1, 3, 4, 4, quality="紫色", item="寻星者望远镜")])
        self.assertEqual(g.cell_state()[3][4], ITEM)
        self.assertIn(("id", "寻星者望远镜", 1, 3, 4, 4), g.new_facts())

    def test_outline_then_quality(self):
        g = FrameGrid()
        g.merge([RegionView(2, 2, 3, 1)])                     # 灰框：品质未知
        self.assertEqual(g.new_facts(), [("ol", 2, 2, 3, 1, None)])
        g.merge([RegionView(2, 2, 3, 1, quality="金色")])      # 同一矩形补上品质
        self.assertEqual(g.new_facts(), [("ol", 2, 2, 3, 1, "金色")])

    def test_no_duplicate_facts(self):
        g = FrameGrid()
        r = RegionView(0, 0, 2, 2, quality="红色")
        g.merge([r])
        g.new_facts()
        g.merge([r])                                          # 重复识别同一块
        self.assertEqual(g.new_facts(), [])

    def test_truncated_ignored(self):
        g = FrameGrid()
        g.merge([RegionView(9, 0, 1, 1, quality="红色", truncated=True)])
        self.assertEqual(g.regions, [])

    def test_better_info_not_downgraded(self):
        g = FrameGrid()
        g.merge([RegionView(5, 5, 2, 2, quality="红色", item="碧波天垂", score=0.9)])
        g.merge([RegionView(5, 5, 2, 2, quality="红色")])      # 这次没认出名字
        self.assertEqual(g.regions[0].item, "碧波天垂")

    def test_ascii_and_items(self):
        g = FrameGrid()
        g.merge([RegionView(0, 0, 1, 1, quality="金色", item="黄釉雅器")])
        self.assertEqual(g.items(), ["黄釉雅器"])
        lines = g.ascii().splitlines()
        self.assertEqual(len(lines), 26)                      # 1 行表头 + 25 行
        self.assertIn("●", lines[1])

    def test_out_of_bounds_rejected(self):
        g = FrameGrid()
        g.merge([RegionView(24, 9, 2, 2, quality="红色")])     # 越界
        self.assertEqual(g.regions, [])


class TestObserve(unittest.TestCase):
    def test_facts_to_observations(self):
        obs = facts_to_observations([
            ("id", "碧波天垂", 1, 2, 2, 2),
            ("ol", 3, 4, 2, 3, "紫色"),
            ("ol", 5, 6, 1, 1, None),
            ("qc", 7, 8, "红色"),
        ])
        self.assertIsInstance(obs[0], ItemIdentity)
        self.assertEqual((obs[0].name, obs[0].y, obs[0].x, obs[0].rows, obs[0].cols),
                         ("碧波天垂", 1, 2, 2, 2))
        self.assertIsInstance(obs[1], OutlineItem)
        self.assertEqual(obs[1].quality, "紫色")
        self.assertIsNone(obs[2].quality)
        self.assertIsInstance(obs[3], QualityCell)

    def test_intel_to_observations(self):
        raw = {
            "total": 37, "total_cells": 142,
            "set_count:紫色,金色,红色": 14,
            "tier_count:金色": 3, "tier_cells:金色": 23,
            "tier_avg:金色": 118080, "cells_avg:9": 70000,
            "tier_sum:金色": 214388,
        }
        obs = intel_to_observations(raw, safe_only=False)
        kinds = [type(o) for o in obs]
        self.assertIn(TotalCount, kinds)
        self.assertIn(TotalCells, kinds)
        self.assertIn(TierSetCount, kinds)
        self.assertIn(TierCount, kinds)
        self.assertIn(TierCells, kinds)
        self.assertIn(TierAvgValue, kinds)
        self.assertIn(CellsAvgValue, kinds)
        self.assertIn(ValueSum, kinds)
        tsc = next(o for o in obs if isinstance(o, TierSetCount))
        self.assertEqual(tsc.qualities, ("紫色", "金色", "红色"))
        self.assertEqual(tsc.n, 14)

    def test_intel_safe_only_keeps_structural(self):
        """默认只喂结构性观测：件数/均价这类"硬筛"会让粒子灭绝（模型 M1 未完成）。"""
        obs = intel_to_observations({
            "total": 37, "total_cells": 142, "tier_count:金色": 3,
            "tier_cells:金色": 23, "tier_avg:金色": 118080,
        })
        kinds = [type(o) for o in obs]
        self.assertIn(TotalCells, kinds)
        self.assertIn(TierCells, kinds)
        self.assertNotIn(TierCount, kinds)
        self.assertNotIn(TierAvgValue, kinds)


class TestSelfcheck(unittest.TestCase):
    def test_identity_counts_full_value(self):
        L = link()
        item = next(it for it in L.catalog.items if it.quality == "红色" and it.shape == (2, 2))
        est = estimate_from_regions([RegionView(0, 0, 2, 2, "红色", item=item.name)], L)
        self.assertEqual(est.total, item.value)
        self.assertEqual(est.alt_total, item.value)

    def test_outline_uses_min_value(self):
        L = link()
        est = estimate_from_regions([RegionView(0, 0, 3, 1, quality="金色")], L)
        self.assertEqual(est.total, L.min_value("金色", 3, 1))

    def test_gray_outline_uses_shape_min(self):
        L = link()
        est = estimate_from_regions([RegionView(0, 0, 1, 5)], L)
        self.assertEqual(est.total, L.min_value(None, 1, 5))

    def test_marker_two_interpretations(self):
        L = link()
        est = estimate_from_regions([RegionView(0, 0, 2, 1, quality="紫色")], L)
        self.assertEqual(est.total, L.min_value("紫色", 2, 1))
        self.assertEqual(est.alt_total, 2 * L.min_value("紫色", None, None))
        self.assertNotEqual(est.total, est.alt_total)

    def test_buff_doubles(self):
        L = link()
        one = estimate_from_regions([RegionView(0, 0, 2, 1, quality="金色")], L)
        two = estimate_from_regions([RegionView(0, 0, 2, 1, quality="金色")], L,
                                    {"金色": 2.0})
        self.assertEqual(two.total, 2 * one.total)

    def test_reconcile_ok_and_bad(self):
        L = link()
        regions = [RegionView(0, 0, 2, 2, "红色", item="碧波天垂")]
        est = estimate_from_regions(regions, L)
        self.assertTrue(reconcile(regions, est.total, L).ok)
        self.assertFalse(reconcile(regions, est.total + 12345, L).ok)
        self.assertFalse(reconcile(regions, None, L).ok)


class TestHudParsers(unittest.TestCase):
    def test_money(self):
        self.assertEqual(parse_money(["700K"]), 700_000)
        self.assertEqual(parse_money(["1.25M"]), 1_250_000)
        self.assertEqual(parse_money(["690K"]), 690_000)
        self.assertEqual(parse_money(["229,841,303"]), 229_841_303)
        self.assertEqual(parse_money(["12.5万"]), 125_000)
        self.assertIsNone(parse_money([""]))

    def test_money_grouped(self):
        self.assertEqual(parse_money_grouped(["当前估价：108,307"]), 108_307)
        self.assertEqual(parse_money_grouped(["378426"]), 378_426)
        self.assertIsNone(parse_money_grouped(["竞拍第2回合"]))

    def test_round(self):
        self.assertEqual(parse_round(["竞拍第2回合"]), 2)
        self.assertEqual(parse_round(["竞拍第1回合"]), 1)
        self.assertIsNone(parse_round(["竞拍结束"]))

    def test_condition(self):
        self.assertEqual(parse_condition(["标准对局"]), "标准对局")
        self.assertEqual(parse_condition(["加倍！"]), "加倍！")
        self.assertEqual(parse_condition(["加倍！！！"]), "加倍！！！")
        self.assertEqual(parse_condition(["闪耀之心"]), "闪耀之心")
        self.assertEqual(parse_condition(["天黑了"]), "天黑了")
        self.assertIsNone(parse_condition([""]))

    def test_crate(self):
        self.assertEqual(parse_crate(["完整的保险箱（高级藏品概率提升）"]),
                         ("完整的保险箱", "真珠场"))
        self.assertEqual(parse_crate(["锈蚀的保险箱（中级藏品概率提升）"]),
                         ("锈蚀的保险箱", "真珠场"))
        self.assertEqual(parse_crate(["螺钿宝箱（古董类概率提升）"]), ("螺钿宝箱", "珊瑚场"))
        self.assertEqual(parse_crate(["浸水的包裹（低级藏品概率提升）"]),
                         ("浸水的包裹", "海贝场"))

    def test_intel(self):
        out = parse_intel([
            "本局内所有金色品质藏品的平均价值为118,080。",
            "本局内所有蓝色品质藏品的总数量为2件。",
            "本局内紫色，金色和红色品质藏品的总件数为14件。",
            "本局内所有金色品质藏品的所占格数为23。",
            "本局内所有藏品所占格数为142。",
        ])
        self.assertEqual(out["tier_avg:金色"], 118_080)
        self.assertEqual(out["tier_count:蓝色"], 2)
        self.assertEqual(out["set_count:紫色,金色,红色"], 14)
        self.assertEqual(out["tier_cells:金色"], 23)
        self.assertEqual(out["total_cells"], 142)

    def test_intel_cells_avg(self):
        out = parse_intel(["本局内9格藏品的平均价值为70,000。"])
        self.assertEqual(out["cells_avg:9"], 70_000)

    def test_slot(self):
        self.assertEqual(parse_slot(["700K"]), ("bid", 700_000))
        self.assertEqual(parse_slot(["1.25M"]), ("bid", 1_250_000))
        self.assertEqual(parse_slot(["第2名"]), ("rank", 2))
        self.assertEqual(parse_slot([""]), ("", None))


class TestLayout(unittest.TestCase):
    def test_16by9_no_offset(self):
        for w, h in ((1280, 720), (1920, 1080), (2560, 1440), (3840, 2160)):
            tf = layout.candidates(w, h)[0]
            self.assertAlmostEqual(tf[0], w / 1920, places=4)
            self.assertAlmostEqual(tf[2], 0.0, places=4)
            self.assertAlmostEqual(tf[3], 0.0, places=4)

    def test_16by10_has_vertical_options(self):
        cands = layout.candidates(2560, 1600)
        s = min(2560 / 1920, 1600 / 1080)
        self.assertTrue(any(abs(c[0] - s) < 1e-6 and c[3] > 1 for c in cands))
        self.assertTrue(any(abs(c[0] - s) < 1e-6 and abs(c[3]) < 1 for c in cands))

    def test_box_to_px(self):
        tf = (4 / 3, 4 / 3, 0.0, 0.0)
        self.assertEqual(layout.box_to_px((0, 0, 1920, 1080), tf, (2560, 1440)),
                         (0, 0, 2560, 1440))
        self.assertEqual(layout.box_to_px((700, 150, 1190, 220), tf, (2560, 1440)),
                         (933, 200, 1587, 293))

    def test_box_clamped_inside_image(self):
        tf = (1.0, 1.0, 0.0, 0.0)
        self.assertEqual(layout.box_to_px((-50, -50, 3000, 3000), tf, (1920, 1080)),
                         (0, 0, 1920, 1080))


class TestKeypad(unittest.TestCase):
    def test_keypad_hint(self):
        from nte_auction.agent.runtime import keypad_hint
        self.assertEqual(keypad_hint(1_234_999), "1·2·3·4·9·9·9")
        self.assertEqual(keypad_hint(1_000_000), "1·0000·00")
        self.assertEqual(keypad_hint(500_000), "5·0000·0")
        self.assertEqual(keypad_hint(30_000), "3·0000")
        self.assertEqual(keypad_hint(0), "")


class TestNormalize(unittest.TestCase):
    """画面归一化：任何分辨率/窗口都先变成 1920×1080。这是"分辨率自适应"的核心。"""

    def test_exact_size_is_identity(self):
        from PIL import Image
        from nte_auction.perception import screen
        im = Image.new("RGB", (1920, 1080), (1, 2, 3))
        out, tf = screen.normalize(im)
        self.assertIs(out, im)
        self.assertEqual(tf, (1.0, 1.0, 0.0, 0.0))

    def test_16by9_downscale_1440p(self):
        from PIL import Image
        from nte_auction.perception import screen
        out, tf = screen.normalize(Image.new("RGB", (2560, 1440)))
        self.assertEqual(out.size, (1920, 1080))
        self.assertAlmostEqual(tf[0], 4 / 3, places=4)
        self.assertEqual((tf[1], tf[2]), (0.0, 0.0))

    def test_letterbox_16by10(self):
        """16:10 窗口：上下有黑边，内容要居中裁出来（ty=80）。"""
        from PIL import Image
        from nte_auction.perception import screen
        out, tf = screen.normalize(Image.new("RGB", (2560, 1600)))
        self.assertEqual(out.size, (1920, 1080))
        self.assertAlmostEqual(tf[0], 2560 / 1920, places=4)
        self.assertAlmostEqual(tf[2], 80, delta=1)
        self.assertEqual(tf[1], 0.0)

    def test_ultrawide_pillarbox(self):
        from PIL import Image
        from nte_auction.perception import screen
        out, tf = screen.normalize(Image.new("RGB", (3440, 1440)))
        self.assertEqual(out.size, (1920, 1080))
        self.assertAlmostEqual(tf[0], 1440 / 1080, places=4)
        self.assertAlmostEqual(tf[1], (3440 - 2560) / 2, delta=1)

    def test_small_window_upscales(self):
        from PIL import Image
        from nte_auction.perception import screen
        out, tf = screen.normalize(Image.new("RGB", (1280, 720)))
        self.assertEqual(out.size, (1920, 1080))
        self.assertAlmostEqual(tf[0], 2 / 3, places=4)

    def test_base_to_client_maps_back(self):
        """归一化的 tf 必须能把 1080p 基准坐标换算回屏幕像素（滚轮落点要用）。"""
        from PIL import Image
        from nte_auction.perception import screen
        _, tf = screen.normalize(Image.new("RGB", (2560, 1440)))
        x, y = screen.base_to_client((1314, 212), tf)
        self.assertAlmostEqual(x, 1752, delta=2)
        self.assertAlmostEqual(y, 283, delta=2)

    def test_resample_name_aliases(self):
        from PIL import Image
        from nte_auction.perception import screen
        self.assertEqual(screen.resample_filter("bilinear"), Image.BILINEAR)
        self.assertEqual(screen.resample_filter("BICUBIC"), Image.BICUBIC)
        self.assertEqual(screen.resample_filter("lanczos"), Image.LANCZOS)
        self.assertEqual(screen.resample_filter("乱写的名字"), Image.LANCZOS)


class TestGridGeometry(unittest.TestCase):
    """网格标定必须跟画面尺寸绑定 —— 否则 1440p 的标定套到 1080p 上会越界崩溃。"""

    def test_grid_fits(self):
        from nte_auction.perception.vision import Vision
        self.assertTrue(Vision.grid_fits((1313.9, 212.2, 56.29), (1920, 1080)))
        self.assertTrue(Vision.grid_fits((1751.8, 283.0, 75.02), (2560, 1440)))
        # 1440p 的标定拿去切 1080p 画面：必须判为不可用（而不是 IndexError）
        self.assertFalse(Vision.grid_fits((1751.8, 283.0, 75.02), (1920, 1080)))
        self.assertFalse(Vision.grid_fits((0, 0, 0.5), (1920, 1080)))
        self.assertFalse(Vision.grid_fits(None, (1920, 1080)))

    def test_rescale_grid(self):
        from nte_auction.perception.vision import Vision
        v = Vision.__new__(Vision)          # 只测几何换算，不加载模板
        v.grid = (1751.99, 283.68, 75.02)
        v.grid_size = (2560, 1440)
        g = v.rescale_grid((1920, 1080))
        self.assertAlmostEqual(g[0], 1314.0, delta=0.6)
        self.assertAlmostEqual(g[1], 212.8, delta=0.6)
        self.assertAlmostEqual(g[2], 56.27, delta=0.3)
        # 宽高比变了 → 不能简单缩放（要重新标定）
        self.assertIsNone(v.rescale_grid((2560, 1600)))
        # 没有记录尺寸就不敢缩放
        v.grid_size = None
        self.assertIsNone(v.rescale_grid((1920, 1080)))


if __name__ == "__main__":
    unittest.main()
