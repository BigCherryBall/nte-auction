"""感知层「固定切片网格」真实三页夹具回归测试。

真实图：
- 回合三页（网格-顶/中/底；中间页用 `固定切片-回合-中.png` 对齐到固定 R9–R18）：
  DARK，EXACT 165,996，17 件；
- 结算三页（结算-网格-顶/中/底；中间页用 `固定切片-结算-中.png`）：DARK，57 件；
  粉色勾选徽章由遮罩感知模板匹配排除后 EXACT 12,984,511。
- 2026-12-21 R2 实机失败三页（仅 566×564 网格裁切，原样嵌入 1080p 采样框）：
  标准对局 19 件，含 8 个 1×1 品质彩格（其中 2 个红色），修复后 EXACT 160,693。
- 2026-12-21 第二局 R2 实机失败三页（同样仅 566×564 网格裁切）：加倍！24 件，
  10 个新增品质彩格中含 1 个紫色彩格；紫彩格按原值 1,988 计且不叠倍率，修复后
  EXACT 671,527（旧算法误 ×2 成 3,976，lower_bound=673,515、delta=-1,988）。
- 2026-12-21 21:24 R1 实机失败三页（仅 566×564 网格裁切）：中页底边暗行夹在
  row17/18 拼接缝，把跨缝的 4×4、2×3 切成 2×4、1×3；修正固定切片后恢复
  14 件、EXACT 179,142 / verified=True。
"""

from __future__ import annotations

import unittest
from pathlib import Path

from PIL import Image

from nte_auction.models.catalog import CatalogItem, ItemType, Quality
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.geometry import GridShape
from nte_auction.models.valuation.contracts import GridItem
from nte_auction.perception.catalog_bridge import CatalogLookup, LegacyCatalogBridge
from nte_auction.perception.grid import (
    GRID_SLICE_BOXES,
    GRID_STITCHED_BOX,
    GRID_VIEW_BOX,
    GridCaptureError,
    GridCaptureResult,
    GridReconciliationStatus,
    grid_item_debug_dict,
    merge_grid_pages,
    reconcile_grid,
)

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
_R2_REAL_GRID_NAMES: tuple[str, ...] = (
    "实测R2-网格-顶.png",
    "实测R2-网格-中.png",
    "实测R2-网格-底.png",
)
_R2_PURPLE_DOUBLE_GRID_NAMES: tuple[str, ...] = (
    "实测R2-加倍-网格-顶.png",
    "实测R2-加倍-网格-中.png",
    "实测R2-加倍-网格-底.png",
)
_R1_CROSS_SEAM_GRID_NAMES: tuple[str, ...] = (
    "实测R1-跨缝-网格-顶.png",
    "实测R1-跨缝-网格-中.png",
    "实测R1-跨缝-网格-底.png",
)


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


def _load_real_grid_pages(names: tuple[str, ...]) -> list[Image.Image]:
    """把实测 debug 纯网格裁切原样贴回 1920×1080 对应采样框。"""
    pages: list[Image.Image] = []
    for name in names:
        with Image.open(P7_EXTRA_DIR / name) as raw:
            crop: Image.Image = raw.convert("RGB")
        if crop.size != (566, 564):
            raise AssertionError(f"实测 R2 网格裁切尺寸应为 566×564，实际 {crop.size}")
        page: Image.Image = Image.new("RGB", (1920, 1080), (0, 0, 0))
        page.paste(crop, (GRID_VIEW_BOX[0], GRID_VIEW_BOX[1]))
        pages.append(page)
    return pages


def _load_r2_real_grid_pages() -> list[Image.Image]:
    return _load_real_grid_pages(_R2_REAL_GRID_NAMES)


def _load_r2_purple_double_grid_pages() -> list[Image.Image]:
    return _load_real_grid_pages(_R2_PURPLE_DOUBLE_GRID_NAMES)


def _load_r1_cross_seam_grid_pages() -> list[Image.Image]:
    return _load_real_grid_pages(_R1_CROSS_SEAM_GRID_NAMES)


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


def _debug_display_pos(payload: dict[str, object]) -> tuple[int, int]:
    display: object = payload.get("display")
    if not isinstance(display, dict):
        raise AssertionError(f"debug 条目缺少 display：{payload!r}")
    return int(display["row"]), int(display["col"])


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


class RealRound2DisplayCellTest(unittest.TestCase):
    """2026-12-21 R2 实机失败回归：1×1 品质彩格按同品质 1×1 最低价计。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.result = merge_grid_pages(
            _load_r2_real_grid_pages(),
            system_estimate=160693,
            buff=FieldBuff.STANDARD,
            round_no=2,
            frame_ids=(40, 41, 42),
        )

    def test_round2_color_only_cells_use_same_quality_1x1_minimum(self) -> None:
        """修复前：2 个红色彩格各按全形状最低 29,977 → lower_bound=120,647；
        修复后：各按同品质 1×1 最低 50,000（「泪滴」）→ lower_bound=160,693。

        差额 2×(50,000-29,977)=40,046，正是用户 R2 对账的 delta。
        """
        result: GridCaptureResult = self.result
        self.assertTrue(result.complete)
        self.assertTrue(result.verified)
        self.assertIs(result.reconciliation.status, GridReconciliationStatus.EXACT)
        self.assertEqual(result.reconciliation.system_estimate, 160693)
        self.assertEqual(result.reconciliation.lower_bound, 160693)
        self.assertEqual(result.reconciliation.known_value, 48969)
        self.assertEqual(result.reconciliation.unknown_value, 111724)
        self.assertEqual(result.reconciliation.delta, 0)
        self.assertEqual(result.reconciliation.counted_items, 19)
        self.assertEqual(len(result.items), 19)
        self.assertEqual(result.issues, ())
        self.assertEqual(
            [page.sampled_rows for page in result.pages],
            [tuple(range(0, 8)), tuple(range(8, 18)), tuple(range(18, 25))],
        )
        self.assertEqual([page.frame_id for page in result.pages], [40, 41, 42])

        payloads: list[dict[str, object]] = [
            grid_item_debug_dict(item) for item in result.items
        ]
        display_payloads: list[dict[str, object]] = [
            payload for payload in payloads if payload["display"] is not None
        ]
        self.assertEqual(len(display_payloads), 8)
        for payload in payloads:
            # pos/display 互斥：两个键都在，但只能有一个非 null。
            self.assertEqual(
                (payload["pos"] is not None) + (payload["display"] is not None), 1
            )
        self.assertTrue(all(payload["pos"] is None for payload in display_payloads))
        self.assertTrue(all(payload["shape"] is None for payload in display_payloads))
        red_displays: list[tuple[int, int]] = sorted(
            _debug_display_pos(payload)
            for payload in display_payloads
            if payload["quality"] == Quality.RED.value
        )
        self.assertEqual(red_displays, [(6, 4), (11, 6)])
        self.assertEqual(
            sorted(
                _debug_display_pos(payload)
                for payload in display_payloads
            ),
            [(0, 0), (2, 1), (2, 2), (6, 4), (6, 8), (9, 8), (11, 6), (12, 2)],
        )

        # 有轮廓的藏品：pos 是占位左上角；display=null；shape=[rows, cols]。
        wheel: dict[str, object] = grid_item_debug_dict(_find_item(result, row=7, col=2))
        self.assertEqual(wheel["pos"], {"row": 7, "col": 2})
        self.assertIsNone(wheel["display"])
        self.assertEqual(wheel["shape"], [3, 3])
        self.assertEqual(wheel["item_id"], 58)
        self.assertEqual(wheel["value"], 27159)


class RealRound2PurpleDoubleDisplayCellTest(unittest.TestCase):
    """2026-12-21 第二局 R2 实机失败回归：加倍！下纯品质紫彩格不叠倍率。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.result = merge_grid_pages(
            _load_r2_purple_double_grid_pages(),
            system_estimate=671527,
            buff=FieldBuff.PURPLE_DOUBLE,
            round_no=2,
            frame_ids=(160, 161, 162),
        )

    def test_purple_display_cell_is_not_doubled_while_confirmed_purple_item_is(self) -> None:
        """修复前：紫色彩格按 1,988×2=3,976 → lower_bound=673,515、delta=-1,988；
        修复后：已揭盲紫件仍 ×2，彩格按原值 1,988 计 → EXACT 671,527。

        R1（同局、加倍！）14 件 EXACT 643,077；R2 只新增超级品鉴的 10 个彩格
        （1 紫、3 绿、5 金、1 白），其余 9 个彩格合计 26,462。估价只涨 28,450，
        余下 1,988 正好是紫色 1×1 最低价原值，证明彩格没有翻倍。
        """
        result: GridCaptureResult = self.result
        self.assertTrue(result.complete)
        self.assertTrue(result.verified)
        self.assertIs(result.reconciliation.status, GridReconciliationStatus.EXACT)
        self.assertIs(result.buff, FieldBuff.PURPLE_DOUBLE)
        self.assertEqual(result.reconciliation.system_estimate, 671527)
        self.assertEqual(result.reconciliation.lower_bound, 671527)
        self.assertEqual(result.reconciliation.known_value, 636364)
        self.assertEqual(result.reconciliation.unknown_value, 35163)
        self.assertEqual(result.reconciliation.delta, 0)
        self.assertEqual(result.reconciliation.counted_items, 24)
        self.assertEqual(result.reconciliation.buffed_items, 1)
        self.assertEqual(len(result.items), 24)
        self.assertEqual(result.issues, ())
        self.assertIn("仅品质彩格最低价按原值计", result.reconciliation.detail)
        self.assertIn("倍率生效 1 件", result.reconciliation.detail)

        # 已揭盲的紫色「拈花小像」仍按 18,075×2=36,150 计入（known_value 对账已覆盖）。
        photo: GridItem = _find_item(result, row=0, col=1)
        self.assertEqual(photo.item_id, 91)
        self.assertEqual(photo.value, 18075)
        self.assertIs(photo.quality, Quality.PURPLE)

        display_payloads: list[dict[str, object]] = [
            grid_item_debug_dict(item) for item in result.items
        ]
        displays: list[dict[str, object]] = [
            payload for payload in display_payloads if payload["display"] is not None
        ]
        self.assertEqual(len(displays), 11)
        purple_displays: list[dict[str, object]] = [
            payload for payload in displays if payload["quality"] == Quality.PURPLE.value
        ]
        self.assertEqual(len(purple_displays), 1)
        purple_display: dict[str, object] = purple_displays[0]
        self.assertEqual(purple_display["display"], {"row": 0, "col": 6})
        self.assertIsNone(purple_display["shape"])
        self.assertEqual(purple_display["item_id"], 0)
        self.assertEqual(purple_display["value"], 0)


class RealRound1CrossSeamGridTest(unittest.TestCase):
    """2026-12-21 21:24 R1 实机失败回归：row17/18 拼接缝不得切断跨缝藏品。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.result = merge_grid_pages(
            _load_r1_cross_seam_grid_pages(),
            system_estimate=179142,
            buff=FieldBuff.STANDARD,
            round_no=1,
            frame_ids=(21, 22, 23),
        )

    def test_cross_seam_items_survive_at_four_by_four_and_two_by_three(self) -> None:
        """修复前：16 件、2 个 2×4 无图鉴候选、2 个 1×3 多算；
        修复后：14 件、4×4 at (16,6) + 2×3 at (17,0)，EXACT 179,142。

        数值闭环：173,865 − 2×1,822（两个 1×3）+ 4,840（2×3 最低价）
        + 4,081（4×4 最低价）= 179,142 = system_estimate。
        """
        result: GridCaptureResult = self.result
        self.assertTrue(result.complete)
        self.assertTrue(result.verified)
        self.assertIs(result.reconciliation.status, GridReconciliationStatus.EXACT)
        self.assertEqual(result.reconciliation.system_estimate, 179142)
        self.assertEqual(result.reconciliation.lower_bound, 179142)
        self.assertEqual(result.reconciliation.known_value, 156438)
        self.assertEqual(result.reconciliation.unknown_value, 22704)
        self.assertEqual(result.reconciliation.delta, 0)
        self.assertEqual(result.reconciliation.counted_items, 14)
        self.assertEqual(result.reconciliation.uncounted_items, 0)
        self.assertEqual(len(result.items), 14)
        self.assertEqual(result.issues, ())

        large: GridItem = _find_item(result, row=16, col=6)
        self.assertEqual(large.shape, GridShape(rows=4, cols=4))
        self.assertEqual(large.item_id, 0)
        self.assertIs(large.quality, Quality.UNKNOWN)
        tall: GridItem = _find_item(result, row=17, col=0)
        self.assertEqual(tall.shape, GridShape(rows=2, cols=3))
        self.assertEqual(tall.item_id, 0)
        self.assertIs(tall.quality, Quality.UNKNOWN)

        # 拼接缝不再制造 (18,6)/(18,0) 的假下半件，也不再有 2×4 轮廓。
        bottoms: set[tuple[int, int]] = {
            (item.pos.row, item.pos.col)
            for item in result.items
            if item.pos is not None and item.pos.row >= 18
        }
        self.assertEqual(bottoms, set())
        self.assertFalse(any(item.shape == GridShape(rows=2, cols=4) for item in result.items))
        self.assertEqual(result.canvas.crop(GRID_STITCHED_BOX).size, (566, 1409))


if __name__ == "__main__":
    unittest.main()
