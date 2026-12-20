"""感知层「固定切片网格」测试：图鉴桥、识别块转换、对账与真实三页回归。

真实图：
- 回合三页（网格-顶/中/底；中间页用 `固定切片-回合-中.png` 对齐到固定 R9–R18）：
  DARK，EXACT 165,996，17 件；
- 结算三页（结算-网格-顶/中/底；中间页用 `固定切片-结算-中.png`）：DARK，57 件；
  粉色勾选徽章由遮罩感知模板匹配排除后 EXACT 12,984,511。
"""

from __future__ import annotations

import unittest
from pathlib import Path

from PIL import Image

from nte_auction.models.catalog import CatalogItem, ItemType, Quality
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.geometry import GridPos, GridShape
from nte_auction.models.valuation.contracts import GridItem
from nte_auction.perception.catalog_bridge import (
    CatalogBridgeError,
    CatalogLookup,
    LegacyCatalogBridge,
    LookupMethod,
    MinValueResult,
    create_vendor_database,
    normalize_catalog_name,
    quality_from_vendor_text,
)
from nte_auction.perception.grid import (
    GRID_SLICE_BOXES,
    GRID_STITCHED_BOX,
    GridCaptureError,
    GridCaptureResult,
    GridItemConversion,
    GridReconciliation,
    GridReconciliationStatus,
    RecognizedBlock,
    grid_items_from_recognized,
    merge_grid_pages,
    reconcile_grid,
)
from nte_auction.perception.vendor.grid_recognizer import ItemDatabase

FIXTURES_DIR: Path = Path(__file__).resolve().parent / "fixtures"
NEW_SCREENSHOT_DIR: Path = FIXTURES_DIR / "new_shot"
P7_EXTRA_DIR: Path = FIXTURES_DIR / "p7_extra"
NEW_CROP_BOX: tuple[int, int, int, int] = (1, 31, 1921, 1111)

NEW_TOP: str = "网格-顶.png"
NEW_MIDDLE: str = "网格-中.png"
NEW_BOTTOM: str = "网格-底.png"
SETTLE_TOP: str = "结算-网格-顶.png"
SETTLE_MIDDLE: str = "结算-网格-中.png"
SETTLE_BOTTOM: str = "结算-网格-底.png"

# 旧夹具的中间页是手动滚动/自动对齐时代的约 10 行位置；固定切片夹具只替换
# 中间页为「按固定 8 行偏移重排的 1920×1080 页」（仅网格区有效、其余黑），
# 顶/底页与 HUD 仍用原图。
_FIXED_MIDDLE_NAMES: dict[str, str] = {
    NEW_MIDDLE: "固定切片-回合-中.png",
    SETTLE_MIDDLE: "固定切片-结算-中.png",
}


def _load_new_page(name: str) -> Image.Image:
    fixed_middle: str | None = _FIXED_MIDDLE_NAMES.get(name)
    if fixed_middle is not None:
        with Image.open(P7_EXTRA_DIR / fixed_middle) as image:
            return image.convert("RGB")
    path: Path = NEW_SCREENSHOT_DIR / name
    with Image.open(path) as image:
        return image.convert("RGB").crop(NEW_CROP_BOX)


def _load_new_pages() -> list[Image.Image]:
    return [_load_new_page(NEW_TOP), _load_new_page(NEW_MIDDLE), _load_new_page(NEW_BOTTOM)]


def _load_settle_pages() -> list[Image.Image]:
    return [
        _load_new_page(SETTLE_TOP),
        _load_new_page(SETTLE_MIDDLE),
        _load_new_page(SETTLE_BOTTOM),
    ]


def _find_item(result: GridCaptureResult, *, row: int, col: int) -> GridItem:
    for item in result.items:
        if item.pos is not None and item.pos.row == row and item.pos.col == col:
            return item
    raise AssertionError(f"结果中不存在 pos=({row},{col}) 的藏品")


def _grid_item_key(item: GridItem) -> tuple[int, int]:
    if item.pos is not None:
        return (item.pos.row, item.pos.col)
    if item.display is not None:
        return (item.display.row, item.display.col)
    raise AssertionError("GridItem 既无 pos 也无 display")


class CatalogBridgeTest(unittest.TestCase):
    bridge: LegacyCatalogBridge

    @classmethod
    def setUpClass(cls) -> None:
        cls.bridge = LegacyCatalogBridge.load_default()

    def test_catalog_and_legacy_cache_counts(self) -> None:
        bridge: LegacyCatalogBridge = self.bridge
        self.assertEqual(bridge.catalog_size, 227)
        self.assertEqual(bridge.legacy_name_count, 227)
        self.assertEqual(len(bridge.legacy_names), 227)
        self.assertEqual(bridge.unresolved_legacy_names, ())
        for name in bridge.legacy_names:
            lookup: CatalogLookup = bridge.lookup(name)
            self.assertIsNotNone(lookup.item, msg=f"旧名未解析：{name}")
            self.assertTrue(lookup.found)
        self.assertEqual(len(set(bridge.legacy_names)), 227)

    def test_alias_method_counts_and_only_free_data_cable_shape_mismatch(self) -> None:
        bridge: LegacyCatalogBridge = self.bridge
        methods: dict[LookupMethod, int] = {method: 0 for method in LookupMethod}
        mismatched: list[str] = []
        for name in bridge.legacy_names:
            lookup: CatalogLookup = bridge.lookup(name)
            methods[lookup.matched_by] += 1
            self.assertIsNotNone(lookup.item, msg=name)
            if not lookup.shape_matches:
                mismatched.append(lookup.legacy_name)
                self.assertTrue(lookup.issues, msg=f"{name} shape_matches=False 却无 issue")
        # 214 个名称归一化后同名（188 精确 + 26 去标点/NFKC），11 个按品质/价值/形状，
        # 2 个按名称包含（能量棒、棉花糖），合计 227；仅 自由数据线 形状方向不一致。
        self.assertEqual(methods[LookupMethod.EXACT_NAME] + methods[LookupMethod.NORMALIZED_NAME], 214)
        self.assertEqual(methods[LookupMethod.QUALITY_VALUE_SHAPE], 11)
        self.assertEqual(methods[LookupMethod.NAME_CONTAINS], 2)
        self.assertEqual(methods[LookupMethod.UNRESOLVED], 0)
        self.assertEqual(mismatched, ["自由数据线"])

    def test_key_aliases_map_to_new_catalog(self) -> None:
        bridge: LegacyCatalogBridge = self.bridge
        expected: tuple[tuple[str, str, int, str], ...] = (
            ("抹茶粉", "「烘焙伴侣」抹茶粉", 1353, "绿色"),
            ("碳烤青花鱼", "炭烤青花鱼", 893, "绿色"),
            ("麟纹", "鳞纹", 3677, "蓝色"),
            ("手机", "「方盒科技」手机", 8848, "蓝色"),
            ("销魂挠挠抓", "销魂挠挠爪", 3598, "蓝色"),
            ("空气清新剂", "Tayge空气清新剂", 1795, "蓝色"),
            ("能量棒", "VitalMax能量棒", 1012, "蓝色"),
            ("大师飞镖", "（未来的）大师飞镖", 996, "蓝色"),
            ("棉花糖", "噗卡好梦棉花糖", 995, "蓝色"),
            ("心猎铁骑L1一击必杀", "心猎铁骑L1-必杀一击", 22847, "金色"),
            ("九格小吃", "九格小食", 240208, "红色"),
            ("崭新的限量排球", "崭新限量排球", 88600, "红色"),
            ("超级储存盘", "超级存储盘", 5121024, "红色"),
        )
        for old_name, new_name, value, quality_text in expected:
            with self.subTest(old_name=old_name):
                lookup: CatalogLookup = bridge.lookup(old_name)
                self.assertIsNotNone(lookup.item)
                item: CatalogItem | None = lookup.item
                if item is None:
                    self.fail("lookup 失败")
                self.assertEqual(item.name, new_name)
                self.assertEqual(item.value, value)
                self.assertEqual(item.quality.value, quality_text)
                self.assertTrue(lookup.shape_matches)
                self.assertEqual(lookup.issues, ())
        # 特殊的两个名称包含回退
        self.assertIs(bridge.lookup("能量棒").matched_by, LookupMethod.NAME_CONTAINS)
        self.assertIs(bridge.lookup("棉花糖").matched_by, LookupMethod.NAME_CONTAINS)
        self.assertIs(bridge.lookup("崭新的限量排球").matched_by, LookupMethod.QUALITY_VALUE_SHAPE)

    def test_free_data_cable_shape_mismatch_is_exposed(self) -> None:
        lookup: CatalogLookup = self.bridge.lookup("自由数据线")
        self.assertIsNotNone(lookup.item)
        item: CatalogItem | None = lookup.item
        if item is None:
            self.fail("自由数据线应能按同名解析")
        self.assertIs(lookup.matched_by, LookupMethod.EXACT_NAME)
        self.assertEqual(item.name, "自由数据线")
        self.assertEqual(item.item_id, 77)
        self.assertEqual(item.value, 11974)
        self.assertIs(item.quality, Quality.GOLD)
        self.assertIs(item.item_type, ItemType.TECH)
        # 新图鉴按 rows,cols 口径是 3 行 1 列；旧缓存是 3 宽 × 1 高 → rows=1, cols=3
        self.assertEqual(item.shape, GridShape(rows=3, cols=1))
        self.assertEqual(lookup.legacy_shape, GridShape(rows=1, cols=3))
        self.assertFalse(lookup.shape_matches)
        self.assertTrue(lookup.issues)
        self.assertIn("形状方向不一致", lookup.issues[0])

    def test_unknown_lookup_returns_unresolved_without_raising(self) -> None:
        for name in ("完全不存在的藏品", "", "   "):
            lookup: CatalogLookup = self.bridge.lookup(name)
            self.assertIsNone(lookup.item)
            self.assertFalse(lookup.found)
            self.assertIs(lookup.matched_by, LookupMethod.UNRESOLVED)
            self.assertTrue(lookup.issues)
        non_legacy: LookupMethod = self.bridge.lookup("完全不存在的藏品").matched_by
        self.assertIs(non_legacy, LookupMethod.UNRESOLVED)

    def test_new_catalog_names_also_lookup(self) -> None:
        exact: CatalogLookup = self.bridge.lookup("崭新限量排球")
        self.assertIsNotNone(exact.item)
        self.assertIs(exact.matched_by, LookupMethod.EXACT_NAME)
        self.assertIsNone(exact.legacy_shape)
        self.assertTrue(exact.shape_matches)
        normalized: CatalogLookup = self.bridge.lookup("艺术画花原")
        self.assertIsNotNone(normalized.item)
        self.assertEqual(normalized.item.name, "艺术画「花原」")
        self.assertIs(normalized.matched_by, LookupMethod.NORMALIZED_NAME)

    def test_min_value_indices(self) -> None:
        bridge: LegacyCatalogBridge = self.bridge
        any_1x1: MinValueResult = bridge.min_value_any_quality(GridShape(rows=1, cols=1))
        self.assertTrue(any_1x1.found)
        self.assertEqual(any_1x1.value, 99)
        self.assertTrue(any_1x1.item_ids)
        self.assertEqual(any_1x1, bridge.min_value_any_quality(GridShape(rows=1, cols=1)))
        self.assertEqual(bridge.min_value_any_quality(GridShape(rows=2, cols=2)).value, 277)
        self.assertEqual(bridge.min_value_any_quality(GridShape(rows=1, cols=3)).value, 1822)
        self.assertEqual(bridge.min_value_any_quality(GridShape(rows=3, cols=1)).value, 239)

        purple_1x1: MinValueResult = bridge.min_value_quality_shape(
            Quality.PURPLE, GridShape(rows=1, cols=1)
        )
        self.assertTrue(purple_1x1.found)
        self.assertEqual(purple_1x1.value, 1988)
        self.assertEqual(bridge.min_value_quality_shape(Quality.WHITE, GridShape(1, 1)).value, 99)
        self.assertEqual(bridge.min_value_quality_shape(Quality.GOLD, GridShape(1, 1)).value, 4975)
        missing_combo: MinValueResult = bridge.min_value_quality_shape(
            Quality.GOLD, GridShape(rows=2, cols=3)
        )
        self.assertFalse(missing_combo.found)
        self.assertEqual(missing_combo.value, 0)
        self.assertEqual(missing_combo.item_ids, ())
        self.assertFalse(
            bridge.min_value_quality_shape(Quality.RED, GridShape(rows=5, cols=4)).found
        )

        self.assertEqual(bridge.min_value_quality(Quality.WHITE).value, 99)
        self.assertEqual(bridge.min_value_quality(Quality.GREEN).value, 496)
        self.assertEqual(bridge.min_value_quality(Quality.BLUE).value, 993)
        self.assertEqual(bridge.min_value_quality(Quality.PURPLE).value, 1988)
        self.assertEqual(bridge.min_value_quality(Quality.GOLD).value, 4975)
        self.assertEqual(bridge.min_value_quality(Quality.RED).value, 29977)
        self.assertFalse(bridge.min_value_quality(Quality.UNKNOWN).found)

        # 任意品质最低价 == 各品质同形状最低价的最小值
        shape: GridShape = GridShape(rows=2, cols=2)
        per_quality: list[int] = []
        for quality in Quality:
            if quality is Quality.UNKNOWN:
                continue
            result: MinValueResult = bridge.min_value_quality_shape(quality, shape)
            if result.found:
                per_quality.append(result.value)
        self.assertEqual(bridge.min_value_any_quality(shape).value, min(per_quality))

    def test_item_for_id_normalize_and_quality_text(self) -> None:
        item: CatalogItem | None = self.bridge.item_for_id(1)
        self.assertIsNotNone(item)
        if item is not None:
            self.assertEqual(item.name, "金锦鲤雕像")
        self.assertIsNone(self.bridge.item_for_id(0))
        self.assertIsNone(self.bridge.item_for_id(999999))
        self.assertEqual(normalize_catalog_name("艺术画「花原」"), normalize_catalog_name("艺术画花原"))
        self.assertEqual(normalize_catalog_name("ＡＢＣ－１２３"), "abc123")

        self.assertIs(quality_from_vendor_text("特殊红色"), Quality.RED)
        self.assertIs(quality_from_vendor_text("红色"), Quality.RED)
        self.assertIs(quality_from_vendor_text("白色"), Quality.WHITE)
        self.assertIs(quality_from_vendor_text("绿色"), Quality.GREEN)
        self.assertIs(quality_from_vendor_text("蓝色"), Quality.BLUE)
        self.assertIs(quality_from_vendor_text("紫色"), Quality.PURPLE)
        self.assertIs(quality_from_vendor_text("金色"), Quality.GOLD)
        self.assertIs(self.bridge.quality_from_vendor_text("特殊红色"), Quality.RED)
        with self.assertRaises(CatalogBridgeError):
            quality_from_vendor_text("不存在的颜色")
        with self.assertRaises(CatalogBridgeError):
            self.bridge.item_for_id(True)

    def test_create_vendor_database(self) -> None:
        database: ItemDatabase = create_vendor_database()
        self.assertEqual(len(database.items), 227)
        self.assertEqual(database.active_set, "1080p")
        self.assertEqual(database.n_templates, 227)


class GridConversionTest(unittest.TestCase):
    bridge: LegacyCatalogBridge

    @classmethod
    def setUpClass(cls) -> None:
        cls.bridge = LegacyCatalogBridge.load_default()

    def test_known_identity_outline_and_colored_shape(self) -> None:
        blocks: list[RecognizedBlock] = [
            RecognizedBlock(
                x=5, y=5, w=3, h=2, color="紫色", item_name="寻星者望远镜", score=0.90
            ),
            RecognizedBlock(x=0, y=4, w=1, h=3, color=None),
            RecognizedBlock(x=2, y=4, w=2, h=2, color="绿色", item_name=None),
            RecognizedBlock(
                x=0, y=8, w=2, h=2, color="红色", item_name="崭新的限量排球", score=0.95
            ),
        ]
        conversion: GridItemConversion = grid_items_from_recognized(blocks, self.bridge)
        self.assertTrue(conversion.complete)
        self.assertEqual(conversion.issues, ())
        self.assertEqual(conversion.truncated_count, 0)
        self.assertEqual(len(conversion.items), 4)
        # 稳定排序：按 pos.row, pos.col
        self.assertEqual(
            [_grid_item_key(item) for item in conversion.items],
            [(4, 0), (4, 2), (5, 5), (8, 0)],
        )

        gray: GridItem = conversion.items[0]
        self.assertIsNone(gray.display)
        self.assertIsNotNone(gray.pos)
        self.assertEqual(gray.shape, GridShape(rows=3, cols=1))
        self.assertIs(gray.quality, Quality.UNKNOWN)
        self.assertEqual(gray.item_id, 0)
        self.assertEqual(gray.value, 0)
        self.assertIs(gray.item_type, ItemType.UNKNOWN)

        colored_shape: GridItem = conversion.items[1]
        self.assertEqual(colored_shape.pos, GridPos(row=4, col=2))
        self.assertEqual(colored_shape.shape, GridShape(rows=2, cols=2))
        self.assertIs(colored_shape.quality, Quality.GREEN)
        self.assertEqual(colored_shape.item_id, 0)
        self.assertEqual(colored_shape.value, 0)

        telescope: GridItem = conversion.items[2]
        scope_lookup: CatalogLookup = self.bridge.lookup("寻星者望远镜")
        self.assertIsNotNone(scope_lookup.item)
        if scope_lookup.item is None:
            self.fail("寻星者望远镜应可解析")
        self.assertEqual(telescope.pos, GridPos(row=5, col=5))
        self.assertEqual(telescope.shape, GridShape(rows=2, cols=3))
        self.assertEqual(telescope.item_id, scope_lookup.item.item_id)
        self.assertEqual(telescope.value, 18317)
        self.assertIs(telescope.quality, Quality.PURPLE)
        self.assertEqual(telescope.shape, scope_lookup.item.shape)

        known_ball: GridItem = conversion.items[3]
        ball_lookup: CatalogLookup = self.bridge.lookup("崭新的限量排球")
        self.assertIsNotNone(ball_lookup.item)
        if ball_lookup.item is None:
            self.fail("崭新限量排球应可解析")
        self.assertEqual(known_ball.pos, GridPos(row=8, col=0))
        self.assertEqual(known_ball.shape, GridShape(rows=2, cols=2))
        self.assertEqual(known_ball.item_id, ball_lookup.item.item_id)
        self.assertEqual(known_ball.item_id, 24)
        self.assertEqual(known_ball.value, 88600)
        self.assertIs(known_ball.quality, Quality.RED)
        self.assertEqual(known_ball.quality, ball_lookup.item.quality)
        self.assertIs(known_ball.item_type, ball_lookup.item.item_type)

        self.assertEqual(conversion.shape_mismatch_count, 0)
        self.assertEqual(conversion.unresolved_identity_count, 0)
        self.assertEqual(conversion.low_confidence_count, 0)
        self.assertEqual(conversion.partial_count, 0)

    def test_no_shape_is_display_only_and_invalid_size_is_issue(self) -> None:
        display_only: list[RecognizedBlock] = [
            RecognizedBlock(
                x=1,
                y=6,
                w=1,
                h=1,
                color="紫色",
                item_name=None,
                score=0.0,
                no_shape=True,
            )
        ]
        conversion: GridItemConversion = grid_items_from_recognized(display_only, self.bridge)
        self.assertTrue(conversion.complete)
        self.assertEqual(len(conversion.items), 1)
        item: GridItem = conversion.items[0]
        self.assertIsNone(item.pos)
        self.assertIsNone(item.shape)
        self.assertEqual(item.display, GridPos(row=6, col=1))
        self.assertIs(item.quality, Quality.PURPLE)
        self.assertEqual(item.item_id, 0)
        self.assertEqual(item.value, 0)
        self.assertIs(item.item_type, ItemType.UNKNOWN)

        # no_shape=True 优先 display：即使带模板名也不当已知 1×1 藏品
        with_name: GridItemConversion = grid_items_from_recognized(
            [
                RecognizedBlock(
                    x=0,
                    y=0,
                    w=1,
                    h=1,
                    color="蓝色",
                    item_name="银铃",
                    score=0.63,
                    no_shape=True,
                )
            ],
            self.bridge,
        )
        self.assertTrue(with_name.complete)
        named_item: GridItem = with_name.items[0]
        self.assertEqual(named_item.display, GridPos(row=0, col=0))
        self.assertIsNone(named_item.pos)
        self.assertIsNone(named_item.shape)
        self.assertEqual(named_item.item_id, 0)
        self.assertEqual(with_name.low_confidence_count, 0)
        self.assertTrue(any("no_shape" in issue for issue in with_name.issues))

        # no_shape=True 但 w/h 非 1×1 → 记录 issue 并保守按展示格（不声称形状）
        invalid: GridItemConversion = grid_items_from_recognized(
            [RecognizedBlock(x=2, y=7, w=2, h=1, color="蓝色", no_shape=True)],
            self.bridge,
        )
        self.assertFalse(invalid.complete)
        self.assertEqual(len(invalid.items), 1)
        conservative: GridItem = invalid.items[0]
        self.assertIsNone(conservative.pos)
        self.assertIsNone(conservative.shape)
        self.assertEqual(conservative.display, GridPos(row=7, col=2))
        self.assertIs(conservative.quality, Quality.BLUE)
        self.assertTrue(any("no_shape=True" in issue and "1×1" in issue for issue in invalid.issues))

    def test_truncated_and_out_of_bounds_blocks_are_skipped_with_issues(self) -> None:
        blocks: list[RecognizedBlock] = [
            RecognizedBlock(x=0, y=24, w=2, h=1, color="金色", truncated=True, cut="bottom"),
            RecognizedBlock(x=9, y=24, w=2, h=1, color="蓝色"),
            RecognizedBlock(x=0, y=0, w=1, h=1, color="白色", item_name="不存在的神秘物品", score=0.9),
        ]
        conversion: GridItemConversion = grid_items_from_recognized(blocks, self.bridge)
        self.assertFalse(conversion.complete)
        self.assertEqual(conversion.truncated_count, 1)
        self.assertEqual(conversion.skipped_count, 1)
        self.assertEqual(len(conversion.items), 1)
        survivor: GridItem = conversion.items[0]
        self.assertEqual(survivor.pos, GridPos(row=0, col=0))
        self.assertTrue(any("截断" in issue for issue in conversion.issues))
        self.assertTrue(any("越界" in issue for issue in conversion.issues))
        self.assertTrue(any("无法桥接" in issue for issue in conversion.issues))
        self.assertEqual(conversion.unresolved_identity_count, 1)

    def test_overlapping_shapes_mark_incomplete(self) -> None:
        blocks: list[RecognizedBlock] = [
            RecognizedBlock(x=0, y=0, w=2, h=2, color="绿色"),
            RecognizedBlock(x=1, y=1, w=1, h=1, color="蓝色"),
        ]
        conversion: GridItemConversion = grid_items_from_recognized(blocks, self.bridge)
        self.assertFalse(conversion.complete)
        self.assertEqual(len(conversion.items), 2)
        self.assertTrue(any("重叠" in issue for issue in conversion.issues))
        self.assertEqual([_grid_item_key(item) for item in conversion.items], [(0, 0), (1, 1)])

    def test_display_inside_outline_is_not_a_shape_overlap(self) -> None:
        blocks: list[RecognizedBlock] = [
            RecognizedBlock(x=0, y=0, w=2, h=2, color="绿色"),
            RecognizedBlock(x=1, y=1, w=1, h=1, color="紫色", no_shape=True),
        ]
        conversion: GridItemConversion = grid_items_from_recognized(blocks, self.bridge)
        self.assertTrue(conversion.complete)
        self.assertFalse(any("重叠" in issue for issue in conversion.issues))

    def test_free_data_cable_shape_mismatch_uses_detected_shape(self) -> None:
        blocks: list[RecognizedBlock] = [
            RecognizedBlock(x=0, y=0, w=3, h=1, color="金色", item_name="自由数据线", score=0.9)
        ]
        conversion: GridItemConversion = grid_items_from_recognized(blocks, self.bridge)
        self.assertTrue(conversion.complete)  # 图鉴数据不一致不是采集结构缺失
        self.assertEqual(conversion.shape_mismatch_count, 1)
        self.assertEqual(len(conversion.items), 1)
        item: GridItem = conversion.items[0]
        self.assertEqual(item.pos, GridPos(row=0, col=0))
        # 检测到 w=3,h=1 → rows=1, cols=3；不按新图鉴 [3,1] 覆盖占格
        self.assertEqual(item.shape, GridShape(rows=1, cols=3))
        self.assertEqual(item.item_id, 77)
        self.assertEqual(item.value, 11974)
        self.assertIs(item.quality, Quality.GOLD)
        self.assertIs(item.item_type, ItemType.TECH)
        joined: str = " | ".join(conversion.issues)
        self.assertIn("自由数据线", joined)
        self.assertIn("shape_matches=False", joined)
        self.assertIn("rows=1,cols=3", joined)
        self.assertIn("rows=3,cols=1", joined)

    def test_unresolved_identity_degrades_to_shape_and_quality(self) -> None:
        blocks: list[RecognizedBlock] = [
            RecognizedBlock(x=0, y=0, w=1, h=2, color="蓝色", item_name="未知旧名XYZ", score=0.9)
        ]
        conversion: GridItemConversion = grid_items_from_recognized(blocks, self.bridge)
        self.assertTrue(conversion.complete)
        self.assertEqual(conversion.unresolved_identity_count, 1)
        item: GridItem = conversion.items[0]
        self.assertEqual(item.pos, GridPos(row=0, col=0))
        self.assertEqual(item.shape, GridShape(rows=2, cols=1))
        self.assertIs(item.quality, Quality.BLUE)
        self.assertEqual(item.item_id, 0)
        self.assertEqual(item.value, 0)
        self.assertIs(item.item_type, ItemType.UNKNOWN)
        self.assertTrue(any("无法桥接" in issue for issue in conversion.issues))

    def test_partial_and_low_confidence_are_reported_but_kept(self) -> None:
        blocks: list[RecognizedBlock] = [
            RecognizedBlock(
                x=0,
                y=0,
                w=1,
                h=1,
                color="金色",
                item_name="绯红宝石",
                score=0.90,
                partial=True,
            ),
            RecognizedBlock(
                x=0,
                y=1,
                w=1,
                h=1,
                color="蓝色",
                item_name="银铃",
                score=0.60,
            ),
        ]
        conversion: GridItemConversion = grid_items_from_recognized(blocks, self.bridge)
        self.assertTrue(conversion.complete)  # complete 只表示结构/覆盖，不是识别全对
        self.assertEqual(len(conversion.items), 2)
        self.assertEqual(conversion.partial_count, 1)
        self.assertEqual(conversion.low_confidence_count, 1)
        self.assertEqual(conversion.items[0].value, 9938)
        self.assertEqual(conversion.items[1].value, 1094)
        self.assertTrue(any("partial=True" in issue for issue in conversion.issues))
        self.assertTrue(any("低置信度身份匹配" in issue for issue in conversion.issues))

    def test_recognized_block_rejects_invalid_fields(self) -> None:
        with self.assertRaises(GridCaptureError):
            RecognizedBlock(x=-1, y=0, w=1, h=1)
        with self.assertRaises(GridCaptureError):
            RecognizedBlock(x=0, y=0, w=0, h=1)
        with self.assertRaises(GridCaptureError):
            RecognizedBlock(x=0, y=0, w=1, h=1, cut="left")
        with self.assertRaises(GridCaptureError):
            RecognizedBlock(x=0, y=0, w=1, h=1, score=float("nan"))


class ReconciliationTest(unittest.TestCase):
    bridge: LegacyCatalogBridge

    @classmethod
    def setUpClass(cls) -> None:
        cls.bridge = LegacyCatalogBridge.load_default()

    def _known_item(self, legacy_name: str, row: int, col: int) -> GridItem:
        lookup: CatalogLookup = self.bridge.lookup(legacy_name)
        item: CatalogItem | None = lookup.item
        if item is None:
            raise AssertionError(f"测试前置失败：{legacy_name} 无法解析")
        return GridItem(
            pos=GridPos(row=row, col=col),
            shape=item.shape,
            item_id=item.item_id,
            value=item.value,
            quality=item.quality,
            item_type=item.item_type,
        )

    def _buff_items(self) -> list[GridItem]:
        return [
            GridItem(pos=GridPos(row=0, col=0), shape=GridShape(rows=1, cols=1), quality=Quality.PURPLE),
            GridItem(pos=GridPos(row=0, col=1), shape=GridShape(rows=1, cols=1), quality=Quality.GOLD),
            GridItem(pos=GridPos(row=0, col=2), shape=GridShape(rows=1, cols=1), quality=Quality.WHITE),
            self._known_item("绯红宝石", 0, 3),
            GridItem(display=GridPos(row=0, col=4), quality=Quality.PURPLE),
        ]

    def test_gold_purple_buff_multipliers_on_synthetic_items(self) -> None:
        items: list[GridItem] = self._buff_items()
        purple_min: int = self.bridge.min_value_quality_shape(Quality.PURPLE, GridShape(1, 1)).value
        gold_min: int = self.bridge.min_value_quality_shape(Quality.GOLD, GridShape(1, 1)).value
        white_min: int = self.bridge.min_value_quality_shape(Quality.WHITE, GridShape(1, 1)).value
        purple_quality_min: int = self.bridge.min_value_quality(Quality.PURPLE).value
        gold_item: CatalogItem | None = self.bridge.lookup("绯红宝石").item
        if gold_item is None:
            self.fail("绯红宝石应可解析")
        gold_known: int = gold_item.value
        base: int = purple_min + gold_min + white_min + gold_known + purple_quality_min
        self.assertEqual(base, 18988)

        cases: tuple[tuple[FieldBuff | None, int, int, int], ...] = (
            (None, 18988, 0, 9938),
            (FieldBuff.DARK, 18988, 0, 9938),
            (FieldBuff.STANDARD, 18988, 0, 9938),
            (FieldBuff.GOLD_DOUBLE, 33901, 2, 19876),
            (FieldBuff.PURPLE_DOUBLE, 22964, 2, 9938),
        )
        for buff, expected, buffed_count, expected_known in cases:
            with self.subTest(buff=buff):
                exact: GridReconciliation = reconcile_grid(items, expected, buff, bridge=self.bridge)
                self.assertIs(exact.status, GridReconciliationStatus.EXACT)
                self.assertEqual(exact.lower_bound, expected)
                self.assertEqual(exact.known_value, expected_known)
                self.assertEqual(exact.unknown_value, expected - expected_known)
                self.assertEqual(exact.delta, 0)
                self.assertEqual(exact.counted_items, 5)
                self.assertEqual(exact.uncounted_items, 0)
                self.assertEqual(exact.buffed_items, buffed_count)
                self.assertIs(exact.buff, buff)
                self.assertIn(str(expected), exact.detail)

                mismatch: GridReconciliation = reconcile_grid(
                    items, expected + 1, buff, bridge=self.bridge
                )
                self.assertIs(mismatch.status, GridReconciliationStatus.MISMATCH)
                self.assertEqual(mismatch.delta, 1)
                self.assertIn("delta=1", mismatch.detail)
                self.assertIn(str(expected + 1), mismatch.detail)

                no_estimate: GridReconciliation = reconcile_grid(
                    items, 0, buff, bridge=self.bridge
                )
                self.assertIs(no_estimate.status, GridReconciliationStatus.NO_ESTIMATE)
                self.assertEqual(no_estimate.lower_bound, expected)
                self.assertEqual(no_estimate.delta, -expected)
                self.assertIn("未读取当前估价", no_estimate.detail)

    def test_shape_only_outline_ignores_quality_buff(self) -> None:
        shape_only: GridItem = GridItem(
            pos=GridPos(row=0, col=0), shape=GridShape(rows=1, cols=1)
        )
        for buff in (None, FieldBuff.GOLD_DOUBLE, FieldBuff.PURPLE_DOUBLE, FieldBuff.DARK):
            with self.subTest(buff=buff):
                result: GridReconciliation = reconcile_grid(
                    [shape_only], 99, buff, bridge=self.bridge
                )
                self.assertIs(result.status, GridReconciliationStatus.EXACT)
                self.assertEqual(result.lower_bound, 99)
                self.assertEqual(result.buffed_items, 0)

    def test_display_only_quality_uses_quality_minimum(self) -> None:
        purple_display: GridItem = GridItem(
            display=GridPos(row=0, col=0), quality=Quality.PURPLE
        )
        purple_quality_min: int = self.bridge.min_value_quality(Quality.PURPLE).value
        self.assertEqual(purple_quality_min, 1988)
        exact: GridReconciliation = reconcile_grid(
            [purple_display], purple_quality_min, FieldBuff.DARK, bridge=self.bridge
        )
        self.assertIs(exact.status, GridReconciliationStatus.EXACT)
        self.assertEqual(exact.lower_bound, 1988)
        doubled: GridReconciliation = reconcile_grid(
            [purple_display], 2 * purple_quality_min, FieldBuff.PURPLE_DOUBLE, bridge=self.bridge
        )
        self.assertIs(doubled.status, GridReconciliationStatus.EXACT)
        self.assertEqual(doubled.lower_bound, 3976)
        self.assertEqual(doubled.buffed_items, 1)
        not_doubled: GridReconciliation = reconcile_grid(
            [purple_display], purple_quality_min, FieldBuff.GOLD_DOUBLE, bridge=self.bridge
        )
        self.assertIs(not_doubled.status, GridReconciliationStatus.EXACT)
        self.assertEqual(not_doubled.lower_bound, 1988)

    def test_incomplete_and_uncounted_are_honest(self) -> None:
        known: GridItem = self._known_item("绯红宝石", 0, 0)
        forced: GridReconciliation = reconcile_grid(
            [known],
            9938,
            FieldBuff.DARK,
            bridge=self.bridge,
            grid_complete=False,
            incomplete_detail="缺少完整可见行 10, 11",
        )
        self.assertIs(forced.status, GridReconciliationStatus.INCOMPLETE)
        self.assertEqual(forced.lower_bound, 9938)
        self.assertIn("缺少完整可见行 10, 11", forced.detail)
        self.assertIn("INCOMPLETE", forced.detail)

        uncounted_only_type: GridItem = GridItem(
            display=GridPos(row=0, col=0), item_type=ItemType.TECH
        )
        uncounted: GridReconciliation = reconcile_grid(
            [uncounted_only_type], 5000, FieldBuff.DARK, bridge=self.bridge
        )
        self.assertIs(uncounted.status, GridReconciliationStatus.INCOMPLETE)
        self.assertEqual(uncounted.lower_bound, 0)
        self.assertEqual(uncounted.counted_items, 0)
        self.assertEqual(uncounted.uncounted_items, 1)
        self.assertEqual(len(uncounted.uncounted_reasons), 1)
        self.assertIn("INCOMPLETE", uncounted.detail)
        self.assertIn("科技类", uncounted.detail)

        no_candidate: GridItem = GridItem(
            pos=GridPos(row=0, col=0),
            shape=GridShape(rows=5, cols=4),
            quality=Quality.RED,
        )
        combo: GridReconciliation = reconcile_grid(
            [no_candidate], 5000, FieldBuff.DARK, bridge=self.bridge
        )
        self.assertIs(combo.status, GridReconciliationStatus.INCOMPLETE)
        self.assertEqual(combo.uncounted_items, 1)
        self.assertIn("无图鉴候选", combo.detail)

        no_estimate_uncounted: GridReconciliation = reconcile_grid(
            [uncounted_only_type], 0, FieldBuff.DARK, bridge=self.bridge
        )
        self.assertIs(no_estimate_uncounted.status, GridReconciliationStatus.NO_ESTIMATE)
        self.assertEqual(no_estimate_uncounted.uncounted_items, 1)

        mixed: GridReconciliation = reconcile_grid(
            [known, uncounted_only_type], 1, FieldBuff.DARK, bridge=self.bridge
        )
        self.assertIs(mixed.status, GridReconciliationStatus.INCOMPLETE)
        self.assertEqual(mixed.counted_items, 1)
        self.assertEqual(mixed.uncounted_items, 1)
        self.assertEqual(mixed.lower_bound, 9938)

    def test_known_identity_prefers_catalog_value(self) -> None:
        gold_item: CatalogItem | None = self.bridge.lookup("绯红宝石").item
        if gold_item is None:
            self.fail("绯红宝石应可解析")
        item: GridItem = GridItem(
            pos=GridPos(row=0, col=0),
            shape=gold_item.shape,
            item_id=gold_item.item_id,
            value=1,  # 故意传入异常 value；已知身份应按图鉴 catalog.value=9938
            quality=gold_item.quality,
            item_type=gold_item.item_type,
        )
        result: GridReconciliation = reconcile_grid(
            [item], 9938, FieldBuff.DARK, bridge=self.bridge
        )
        self.assertIs(result.status, GridReconciliationStatus.EXACT)
        self.assertEqual(result.lower_bound, 9938)
        self.assertEqual(result.known_value, 9938)


class RealGridFixturesTest(unittest.TestCase):
    bridge: LegacyCatalogBridge
    new_pages: list[Image.Image]
    settle_pages: list[Image.Image]
    new_result: GridCaptureResult
    settle_result: GridCaptureResult

    @classmethod
    def setUpClass(cls) -> None:
        cls.bridge = LegacyCatalogBridge.load_default()
        cls.new_pages = _load_new_pages()
        cls.settle_pages = _load_settle_pages()
        cls.new_result = merge_grid_pages(
            cls.new_pages,
            system_estimate=165996,
            buff=FieldBuff.DARK,
            frame_ids=(101, 102, 103),
            round_no=4,
        )
        cls.settle_result = merge_grid_pages(
            cls.settle_pages,
            system_estimate=12984511,
            buff=FieldBuff.DARK,
            round_no=6,
        )

    def test_fixed_slice_pages_and_canvas(self) -> None:
        expected_rows = (
            tuple(range(0, 8)),
            tuple(range(8, 18)),
            tuple(range(18, 25)),
        )
        for name, result in (("round", self.new_result), ("settle", self.settle_result)):
            with self.subTest(group=name):
                self.assertEqual(len(result.pages), 3)
                top, middle, bottom = result.pages
                self.assertEqual(top.page_index, 0)
                self.assertEqual(middle.page_index, 1)
                self.assertEqual(bottom.page_index, 2)
                self.assertEqual([p.role.value for p in result.pages], ["top", "middle", "bottom"])
                self.assertEqual(tuple(p.sampled_rows for p in result.pages), expected_rows)
                self.assertIsNotNone(result.canvas)
                if result.canvas is not None:
                    self.assertEqual(result.canvas.size, (1920, 1622))
                    self.assertEqual(result.canvas.mode, "RGB")
        self.assertEqual(self.new_result.round_no, 4)
        self.assertEqual(self.settle_result.round_no, 6)
        self.assertTrue(all(page.has_frame_id for page in self.new_result.pages))
        self.assertEqual(tuple(page.frame_id for page in self.new_result.pages), (101, 102, 103))
        self.assertFalse(any(page.has_frame_id for page in self.settle_result.pages))
        self.assertEqual(tuple(page.frame_id for page in self.settle_result.pages), (0, 0, 0))
        self.assertEqual(GRID_SLICE_BOXES[0][1], GRID_STITCHED_BOX[1])

    def test_new_three_pages_exact_reconciliation(self) -> None:
        result: GridCaptureResult = self.new_result
        self.assertTrue(result.complete)
        self.assertTrue(result.verified)
        self.assertIs(result.reconciliation.status, GridReconciliationStatus.EXACT)
        self.assertEqual(result.reconciliation.lower_bound, 165996)
        self.assertEqual(result.reconciliation.known_value, 162545)
        self.assertEqual(result.reconciliation.unknown_value, 3451)
        self.assertEqual(result.reconciliation.delta, 0)
        self.assertEqual(result.reconciliation.counted_items, 17)
        self.assertEqual(result.reconciliation.uncounted_items, 0)
        self.assertEqual(result.reconciliation.buffed_items, 0)
        self.assertEqual(len(result.items), 17)
        self.assertEqual(result.issues, ())
        self.assertIs(result.buff, FieldBuff.DARK)
        self.assertIn("165996", result.reconciliation.detail)
        self.assertIn("DARK", result.reconciliation.detail)
        self.assertIn("无金额倍率", result.reconciliation.detail)

        # 崭新的限量排球 → 崭新限量排球；x=8,y=0,w=2,h=2
        ball: GridItem = _find_item(result, row=0, col=8)
        self.assertEqual(ball.shape, GridShape(rows=2, cols=2))
        self.assertEqual(ball.item_id, 24)
        self.assertEqual(ball.value, 88600)
        self.assertIs(ball.quality, Quality.RED)
        self.assertIs(ball.item_type, ItemType.DAILY)
        ball_catalog: CatalogItem | None = self.bridge.item_for_id(24)
        self.assertIsNotNone(ball_catalog)
        if ball_catalog is not None:
            self.assertEqual(ball_catalog.name, "崭新限量排球")

        # 灿金环；x=3,y=0,w=1,h=2 → rows=2, cols=1
        ring: GridItem = _find_item(result, row=0, col=3)
        self.assertEqual(ring.shape, GridShape(rows=2, cols=1))
        self.assertEqual(ring.value, 38316)
        self.assertIs(ring.quality, Quality.GOLD)
        ring_catalog: CatalogItem | None = self.bridge.lookup("灿金环").item
        self.assertIsNotNone(ring_catalog)
        if ring_catalog is not None:
            self.assertEqual(ring.item_id, ring_catalog.item_id)

        fish: GridItem = _find_item(result, row=6, col=0)
        self.assertEqual(fish.shape, GridShape(rows=5, cols=5))
        self.assertEqual(fish.item_id, 138)
        self.assertEqual(fish.value, 9952)
        self.assertIs(fish.quality, Quality.BLUE)

        fading: GridItem = _find_item(result, row=2, col=0)
        self.assertEqual(fading.shape, GridShape(rows=3, cols=2))
        self.assertEqual(fading.value, 3351)
        self.assertEqual(fading.item_id, 152)

        gold_plate: GridItem = _find_item(result, row=2, col=3)
        self.assertEqual(gold_plate.shape, GridShape(rows=1, cols=1))
        self.assertEqual(gold_plate.value, 496)
        self.assertIs(gold_plate.quality, Quality.GREEN)

        roller: GridItem = _find_item(result, row=17, col=0)
        self.assertEqual(roller.shape, GridShape(rows=1, cols=2))
        self.assertEqual(roller.value, 1210)
        self.assertIs(roller.quality, Quality.GREEN)

        figure: GridItem = _find_item(result, row=17, col=2)
        self.assertEqual(figure.shape, GridShape(rows=2, cols=3))
        self.assertEqual(figure.value, 18075)

        ball_paddle: GridItem = _find_item(result, row=18, col=9)
        self.assertEqual(ball_paddle.shape, GridShape(rows=1, cols=1))
        self.assertEqual(ball_paddle.value, 548)
        self.assertIs(ball_paddle.quality, Quality.GREEN)
        self.assertEqual(ball_paddle.item_id, 204)

        # 8 件灰轮廓最低价合计 3451
        gray_items: list[GridItem] = [
            item for item in result.items if item.item_id == 0 and item.shape is not None
        ]
        self.assertEqual(len(gray_items), 8)
        gray_sum: int = 0
        for item in gray_items:
            if item.shape is not None:
                gray_sum += self.bridge.min_value_any_quality(item.shape).value
        self.assertEqual(gray_sum, 3451)
        self.assertEqual(result.reconciliation.unknown_value, 3451)

    def test_settle_three_pages_exact_with_check_overlay(self) -> None:
        """结算全揭盲三页：粉色勾选徽章被遮罩感知匹配排除后 EXACT / verified。

        P3 旧结果是 MISMATCH（lower_bound=12,988,989，delta=-4,478）：8 个 1×1
        被粉色勾选徽章遮住，其中 4 件完全认不出（fallback 到品质最低价 6,063）、
        4 件低置信（且 r9c6 的徽章粉色会被误认成“绯红宝石”）。遮罩感知匹配把
        徽章（含描边）从 NCC/色相打分里排除后，8 件全部以 ≥0.83 的分数识别：
        r0c9 银铃 1094、r6c1 炫彩扭蛋 2011、r9c6 落日珍珠 4975、
        r9c7 猫丸秘制豚骨拉面 9040、r9c9 劲爽冰川 99、r14c0 月白沙 2441、
        r15c0 蓝釉瓶 1616、r15c9 鎏金坠 1997（合计 23,273）。
        这些身份来自模板匹配，不是按估价反推；对账 exact 仍由既有严格规则判定。
        """
        result: GridCaptureResult = self.settle_result
        self.assertTrue(result.complete)  # 识别转换结构完整
        self.assertTrue(result.verified)  # 严格 EXACT 且无 conversion issue
        self.assertIs(result.reconciliation.status, GridReconciliationStatus.EXACT)
        self.assertEqual(result.reconciliation.system_estimate, 12984511)
        self.assertEqual(result.reconciliation.lower_bound, 12984511)
        self.assertEqual(result.reconciliation.known_value, 12984511)
        self.assertEqual(result.reconciliation.unknown_value, 0)
        self.assertEqual(result.reconciliation.delta, 0)
        self.assertEqual(result.reconciliation.counted_items, 57)
        self.assertEqual(result.reconciliation.uncounted_items, 0)
        self.assertEqual(result.reconciliation.buffed_items, 0)
        self.assertEqual(len(result.items), 57)
        self.assertEqual(result.issues, ())
        self.assertIn("12984511", result.reconciliation.detail)
        self.assertIn("DARK", result.reconciliation.detail)
        self.assertIn("无金额倍率", result.reconciliation.detail)

        # 8 个被勾选徽章遮挡的 1×1：身份/价值/品质（不再有 item_id=0 或低置信 issue）
        expected_overlay_cells: dict[tuple[int, int], tuple[str, int, Quality]] = {
            (0, 9): ("银铃", 1094, Quality.BLUE),
            (6, 1): ("炫彩扭蛋", 2011, Quality.PURPLE),
            (9, 6): ("落日珍珠", 4975, Quality.GOLD),
            (9, 7): ("猫丸秘制豚骨拉面", 9040, Quality.GOLD),
            (9, 9): ("劲爽冰川", 99, Quality.WHITE),
            (14, 0): ("月白沙", 2441, Quality.PURPLE),
            (15, 0): ("蓝釉瓶", 1616, Quality.BLUE),
            (15, 9): ("鎏金坠", 1997, Quality.PURPLE),
        }
        for (row, col), (name, value, quality) in expected_overlay_cells.items():
            with self.subTest(cell=(row, col)):
                item: GridItem = _find_item(result, row=row, col=col)
                lookup: CatalogLookup = self.bridge.lookup(name)
                catalog: CatalogItem | None = lookup.item
                self.assertIsNotNone(catalog)
                if catalog is None:
                    continue
                self.assertEqual(item.shape, GridShape(rows=1, cols=1))
                self.assertEqual(item.item_id, catalog.item_id)
                self.assertEqual(item.value, value)
                self.assertIs(item.quality, quality)
                self.assertIs(item.item_type, catalog.item_type)
        self.assertFalse([item for item in result.items if item.item_id == 0])
        self.assertEqual(
            sum(
                _find_item(result, row=row, col=col).value
                for row, col in expected_overlay_cells
            ),
            23273,
        )
        # 被徽章粉色误导的“绯红宝石”不应出现在结算结果里（r9c6 是落日珍珠）
        crimson: CatalogLookup = self.bridge.lookup("绯红宝石")
        self.assertIsNotNone(crimson.item)
        if crimson.item is not None:
            self.assertFalse(
                any(item.item_id == crimson.item.item_id for item in result.items)
            )

        # 严格口径不变：估价差 1 仍 MISMATCH，不 verified。
        changed: GridCaptureResult = merge_grid_pages(
            self.settle_pages,
            system_estimate=12984510,
            buff=FieldBuff.DARK,
            round_no=6,
        )
        self.assertTrue(changed.complete)
        self.assertFalse(changed.verified)
        self.assertIs(changed.reconciliation.status, GridReconciliationStatus.MISMATCH)
        self.assertEqual(changed.reconciliation.lower_bound, 12984511)
        self.assertEqual(changed.reconciliation.delta, -1)
        self.assertTrue(any("对账不一致" in issue for issue in changed.issues))

        # 关键物品（含多个旧名→新名 / 4x1 长条 / 5×5 大件）
        white_dragon: GridItem = _find_item(result, row=0, col=8)
        self.assertEqual(white_dragon.shape, GridShape(rows=4, cols=1))
        self.assertEqual(white_dragon.item_id, 12)
        self.assertEqual(white_dragon.value, 300000)
        self.assertIs(white_dragon.quality, Quality.RED)

        bi_bo: GridItem = _find_item(result, row=3, col=4)
        self.assertEqual(bi_bo.shape, GridShape(rows=2, cols=2))
        self.assertEqual(bi_bo.item_id, 4)
        self.assertEqual(bi_bo.value, 11235813)
        self.assertIs(bi_bo.quality, Quality.RED)

        astrolabe: GridItem = _find_item(result, row=10, col=5)
        self.assertEqual(astrolabe.shape, GridShape(rows=5, cols=5))
        self.assertEqual(astrolabe.item_id, 51)
        self.assertEqual(astrolabe.value, 51077)

        old_case: GridItem = _find_item(result, row=19, col=0)
        self.assertEqual(old_case.shape, GridShape(rows=2, cols=3))
        self.assertEqual(old_case.item_id, 8)
        self.assertEqual(old_case.value, 577777)

        marshmallow: GridItem = _find_item(result, row=17, col=9)
        self.assertEqual(marshmallow.item_id, 176)
        self.assertEqual(marshmallow.value, 995)
        self.assertEqual(marshmallow.quality, Quality.BLUE)
        marshmallow_catalog: CatalogItem | None = self.bridge.item_for_id(176)
        self.assertIsNotNone(marshmallow_catalog)
        if marshmallow_catalog is not None:
            self.assertEqual(marshmallow_catalog.name, "噗卡好梦棉花糖")

        scratched: GridItem = _find_item(result, row=11, col=3)
        self.assertEqual(scratched.item_id, 150)
        self.assertEqual(scratched.value, 3598)
        self.assertEqual(scratched.shape, GridShape(rows=3, cols=2))
        scratched_catalog: CatalogItem | None = self.bridge.item_for_id(150)
        self.assertIsNotNone(scratched_catalog)
        if scratched_catalog is not None:
            self.assertEqual(scratched_catalog.name, "销魂挠挠爪")

        riders: GridItem = _find_item(result, row=13, col=1)
        self.assertEqual(riders.item_id, 59)
        self.assertEqual(riders.value, 22847)
        self.assertEqual(riders.shape, GridShape(rows=3, cols=2))
        riders_catalog: CatalogItem | None = self.bridge.item_for_id(59)
        self.assertIsNotNone(riders_catalog)
        if riders_catalog is not None:
            self.assertEqual(riders_catalog.name, "心猎铁骑L1-必杀一击")

    def test_all_real_results_have_valid_sorted_non_overlapping_items(self) -> None:
        for name, result in (
            ("round", self.new_result),
            ("settle", self.settle_result),
        ):
            with self.subTest(group=name):
                self.assertEqual(len(result.items), result.reconciliation.counted_items)
                keys: list[tuple[int, int]] = [_grid_item_key(item) for item in result.items]
                self.assertEqual(keys, sorted(keys))
                occupied: set[tuple[int, int]] = set()
                for item in result.items:
                    self.assertIsInstance(item, GridItem)
                    if item.shape is not None:
                        self.assertIsNotNone(item.pos)
                        self.assertIsNone(item.display)
                        if item.pos is None:
                            self.fail("shape 已知却没有 pos")
                        self.assertTrue(1 <= item.shape.rows <= 5)
                        self.assertTrue(1 <= item.shape.cols <= 5)
                        self.assertLessEqual(item.pos.row + item.shape.rows, 25)
                        self.assertLessEqual(item.pos.col + item.shape.cols, 10)
                        for dr in range(item.shape.rows):
                            for dc in range(item.shape.cols):
                                cell: tuple[int, int] = (item.pos.row + dr, item.pos.col + dc)
                                self.assertNotIn(cell, occupied, msg=f"{name} 出现轮廓重叠 {cell}")
                                occupied.add(cell)
                    else:
                        self.assertIsNone(item.pos)
                        self.assertIsNotNone(item.display)
                self.assertFalse(any("截断" in issue for issue in result.issues))
                self.assertFalse(any("重叠" in issue for issue in result.issues))
                self.assertFalse(any("越界" in issue for issue in result.issues))

    def test_changed_and_zero_estimate_never_verify(self) -> None:
        mismatch: GridCaptureResult = merge_grid_pages(
            self.new_pages,
            system_estimate=165997,
            buff=FieldBuff.DARK,
        )
        self.assertTrue(mismatch.complete)
        self.assertFalse(mismatch.verified)
        self.assertIs(mismatch.reconciliation.status, GridReconciliationStatus.MISMATCH)
        self.assertEqual(mismatch.reconciliation.lower_bound, 165996)
        self.assertEqual(mismatch.reconciliation.delta, 1)
        self.assertIn("delta=1", mismatch.reconciliation.detail)
        self.assertTrue(any("对账不一致" in issue for issue in mismatch.issues))

        no_estimate: GridCaptureResult = merge_grid_pages(
            self.new_pages,
            system_estimate=0,
            buff=FieldBuff.DARK,
        )
        self.assertTrue(no_estimate.complete)
        self.assertFalse(no_estimate.verified)
        self.assertIs(no_estimate.reconciliation.status, GridReconciliationStatus.NO_ESTIMATE)
        self.assertEqual(no_estimate.reconciliation.lower_bound, 165996)
        self.assertEqual(no_estimate.reconciliation.delta, -165996)
        self.assertIn("未读取当前估价", no_estimate.reconciliation.detail)
        self.assertTrue(any("未读取当前估价" in issue for issue in no_estimate.issues))

    def test_input_validation_errors(self) -> None:
        pages: list[Image.Image] = self.new_pages
        with self.assertRaisesRegex(GridCaptureError, "恰好 3 页"):
            merge_grid_pages(pages[:2], system_estimate=0, buff=None)
        with self.assertRaisesRegex(GridCaptureError, "RGB"):
            merge_grid_pages(
                [pages[0].convert("RGBA"), pages[1], pages[2]],
                system_estimate=0,
                buff=None,
            )
        bad_size: Image.Image = pages[0].resize((1922, 1112))
        with self.assertRaisesRegex(GridCaptureError, "1920×1080"):
            merge_grid_pages(
                [bad_size, pages[1], pages[2]],
                system_estimate=0,
                buff=None,
            )
        with self.assertRaisesRegex(GridCaptureError, "system_estimate"):
            merge_grid_pages(pages, system_estimate=-1, buff=None)
        with self.assertRaisesRegex(GridCaptureError, "round_no"):
            merge_grid_pages(pages, system_estimate=0, buff=None, round_no=7)
        with self.assertRaisesRegex(GridCaptureError, "frame_ids"):
            merge_grid_pages(pages, system_estimate=0, buff=None, frame_ids=(1, 2))
        with self.assertRaisesRegex(GridCaptureError, "frame_ids"):
            merge_grid_pages(pages, system_estimate=0, buff=None, frame_ids=(1, 2, 3, 4))
        with self.assertRaises(GridCaptureError):
            reconcile_grid([], -1, FieldBuff.DARK)


if __name__ == "__main__":
    unittest.main()
