# -*- coding: utf-8 -*-
"""P7 结算全揭盲网格：粉色勾选徽章遮罩感知匹配 + 真实夹具端到端回归。

背景：P3 的 ``结算-网格-顶/中/底.png`` 中，每个藏品中心叠了粉色勾选徽章，1×1
图标大半被遮住。旧实现把徽章像素一起算进 NCC/色相：4 个 1×1 认不出、4 个低
置信（其中 r9c6 把“落日珍珠”误认成“绯红宝石”），合并后 lower_bound=12,988,989、
delta=-4,478、MISMATCH，``settlement_observation_from_read`` 默认拒绝。

本文件锁定：
- 正常网格（无徽章）不会触发遮罩；结算三页检测到足够多的徽章块；
- 遮罩感知匹配后 8 个被遮挡的 1×1 全部正确且分数 ≥ 0.83；
- 用合成卡片（真实模板 + 画上的粉色徽章）证明不是针对固定截图坐标的特例；
- 对账仍按严格 EXACT 口径（改 1 元即 MISMATCH），adapter 默认 verified 门可放行；
- P4 新结算截图：``拍卖结算-跳过动画后.png`` 的 HUD 完整可用；
  ``拍卖结算-动画中.png`` 缺 bonus 且数值是动画中的临时值，不可用作结算记录。
"""

from __future__ import annotations

import dataclasses
import importlib.util
import unittest
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from nte_auction.adapter.perception import (
    PerceptionAssemblyError,
    settlement_observation_from_read,
)
from nte_auction.domain.enums import GameResult, PageKind
from nte_auction.models.catalog import CatalogItem, Quality
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.geometry import GridShape
from nte_auction.models.valuation.contracts import GridItem
from nte_auction.perception import ReadOnlyInterpreter, ScreenRead
from nte_auction.perception.catalog_bridge import CatalogLookup, LegacyCatalogBridge
from nte_auction.perception.grid import (
    DEFAULT_GRID,
    GridCaptureResult,
    GridReconciliationStatus,
    _cached_vendor_database,
    merge_grid_pages,
    recognize_single_grid_page,
)
from nte_auction.perception.hud import SettlementHudObservation
from nte_auction.perception.ocr import RapidOcrReader
from nte_auction.perception.vendor import grid_recognizer as vendor
from tests.perception_fixture_support import load_new_shot, load_old_shot
from tests.test_perception_grid import _find_item, _load_settle_pages

ROOT: Path = Path(__file__).resolve().parent.parent
P4_DIR: Path = ROOT / "tests" / "fixtures" / "p4_extra"

# 8 个被粉色勾选徽章遮挡的 1×1：(row, col) -> (模板名, 图鉴价值, 品质)
OVERLAY_CELLS: dict[tuple[int, int], tuple[str, int, Quality]] = {
    (0, 9): ("银铃", 1094, Quality.BLUE),
    (6, 1): ("炫彩扭蛋", 2011, Quality.PURPLE),
    (9, 6): ("落日珍珠", 4975, Quality.GOLD),
    (9, 7): ("猫丸秘制豚骨拉面", 9040, Quality.GOLD),
    (9, 9): ("劲爽冰川", 99, Quality.WHITE),
    (14, 0): ("月白沙", 2441, Quality.PURPLE),
    (15, 0): ("蓝釉瓶", 1616, Quality.BLUE),
    (15, 9): ("鎏金坠", 1997, Quality.PURPLE),
}

_SETTLE_RESULT: list[GridCaptureResult] = []


def _settle_result() -> GridCaptureResult:
    """缓存一次结算三页合并结果（多个测试类共用，避免重复识别）。"""
    if not _SETTLE_RESULT:
        _SETTLE_RESULT.append(
            merge_grid_pages(
                _load_settle_pages(),
                system_estimate=12984511,
                buff=FieldBuff.DARK,
                round_no=6,
            )
        )
    return _SETTLE_RESULT[0]


def _vendor_view_and_regions(image: Image.Image, rows: int = 25) -> tuple[np.ndarray, list]:
    """按 ``vendor.recognize_frame`` 的同一裁法取 view 与其网格区块。"""
    g = DEFAULT_GRID
    full = np.array(image.convert("RGB"))
    vy0 = int(round(g.origin_y))
    vy1 = min(full.shape[0], int(round(g.origin_y + rows * g.cell_size)))
    vx1 = min(full.shape[1], int(round(g.origin_x + g.cols * g.cell_size)) + 2)
    view = full[vy0:vy1, :vx1]
    regions = vendor.segment_grid(
        view,
        cell_size=g.cell_size,
        cols=g.cols,
        rows=rows,
        origin_x=g.origin_x,
        origin_y=0.0,
    )
    return view, regions


def _cell_rect(row: int, col: int) -> tuple[int, int, int, int]:
    """view 坐标系下 (row, col) 的像素框（与 segment_grid 的取整一致）。"""
    g = DEFAULT_GRID
    px0 = int(round(g.origin_x + col * g.cell_size))
    px1 = int(round(g.origin_x + (col + 1) * g.cell_size))
    py0 = int(round(row * g.cell_size))
    py1 = int(round((row + 1) * g.cell_size))
    return px0, py0, px1, py1


def _real_ocr_ready() -> bool:
    if importlib.util.find_spec("rapidocr") is None:
        return False
    return (
        (P4_DIR / "拍卖结算-跳过动画后.png").is_file()
        and (P4_DIR / "拍卖结算-动画中.png").is_file()
        and (ROOT / "tests" / "fixtures" / "new_shot" / "结算-网格-顶.png").is_file()
    )


REAL_OCR_READY: bool = _real_ocr_ready()


class CheckOverlayDetectorTest(unittest.TestCase):
    """徽章检测：结算页命中，普通网格不命中（不误伤天然粉色藏品）。"""

    def test_settlement_pages_have_check_badges(self) -> None:
        result = _settle_result()
        assert result.canvas is not None
        view, regions = _vendor_view_and_regions(result.canvas)
        mask, count = vendor.detect_check_overlay(view, regions, DEFAULT_GRID.cell_size)
        self.assertIsNotNone(mask)
        if mask is None:
            return
        self.assertEqual(mask.shape, view.shape[:2])
        self.assertTrue(mask.dtype == bool)
        self.assertGreaterEqual(count, 50)
        # 8 个被遮挡的 1×1 中心都应有徽章像素被遮罩
        for row, col in OVERLAY_CELLS:
            px0, py0, px1, py1 = _cell_rect(row, col)
            covered = int(mask[py0:py1, px0:px1].sum())
            self.assertGreater(covered, 100, msg=f"r{row}c{col} 未被徽章遮罩覆盖")

    def test_normal_grid_pages_do_not_trigger_overlay(self) -> None:
        for name, image in (
            ("new:网格-顶.png", load_new_shot("网格-顶.png")),
            ("new:拍卖结算-别人拿下.png", load_new_shot("拍卖结算-别人拿下.png")),
            ("old:对局2-第二回合.png", load_old_shot("对局2-第二回合.png")),
        ):
            with self.subTest(page=name):
                view, regions = _vendor_view_and_regions(image, rows=10)
                mask, count = vendor.detect_check_overlay(
                    view, regions, DEFAULT_GRID.cell_size
                )
                self.assertIsNone(mask)
                self.assertEqual(count, 0)

    def test_second_real_checkmark_page_is_generic(self) -> None:
        """另一张真实勾选结算单页（不同回合/物品）同样能检测并读出被遮挡 1×1。"""
        page = load_new_shot("拍卖结算-我拿下.png")
        view, regions = _vendor_view_and_regions(page, rows=10)
        mask, count = vendor.detect_check_overlay(view, regions, DEFAULT_GRID.cell_size)
        self.assertIsNotNone(mask)
        self.assertGreaterEqual(count, 20)
        result = recognize_single_grid_page(page, system_estimate=628_180, buff=None)
        self.assertFalse(result.complete)  # 单页诊断恒不完整，不能当整仓真值
        expected = {
            (0, 0): ("劲爽冰川", 99, Quality.WHITE),
            (0, 3): ("蔚蓝旋律", 3037, Quality.PURPLE),
            (0, 4): ("扭扭饼干", 1021, Quality.BLUE),
            (0, 6): ("桂冠", 7648, Quality.GOLD),
            (0, 7): ("银铃", 1094, Quality.BLUE),
            (1, 6): ("焰火海鲜饭", 2035, Quality.PURPLE),
            (1, 7): ("复古暖灯", 995, Quality.BLUE),
            (3, 4): ("扭扭饼干", 1021, Quality.BLUE),
            (4, 9): ("漫画书", 1114, Quality.BLUE),
        }
        bridge: LegacyCatalogBridge = LegacyCatalogBridge.load_default()
        for (row, col), (name, value, quality) in expected.items():
            with self.subTest(cell=(row, col)):
                item: GridItem = _find_item(result, row=row, col=col)
                self.assertEqual(item.value, value)
                self.assertIs(item.quality, quality)
                catalog: CatalogItem | None = bridge.lookup(name).item
                self.assertIsNotNone(catalog)
                if catalog is not None:
                    self.assertEqual(item.item_id, catalog.item_id)


class CheckOverlayMatchingTest(unittest.TestCase):
    """遮罩感知匹配：只排除徽章像素，恢复被遮挡 1×1 的身份。"""

    def test_overlay_mask_restores_former_unknown_and_misidentified_cells(self) -> None:
        result = _settle_result()
        assert result.canvas is not None
        view, regions = _vendor_view_and_regions(result.canvas)
        mask, _count = vendor.detect_check_overlay(view, regions, DEFAULT_GRID.cell_size)
        self.assertIsNotNone(mask)
        if mask is None:
            return
        db = _cached_vendor_database()
        cs = DEFAULT_GRID.cell_size

        def match(row: int, col: int, color: str, overlay: np.ndarray | None):
            px0, py0, px1, py1 = _cell_rect(row, col)
            return vendor.match_item(
                view,
                px0,
                py0,
                px1,
                py1,
                db.candidates(color, 1, 1),
                min_score=0.60,
                cell_size=cs,
                overlay_mask=overlay,
            )

        # r9c6：不遮罩时粉色徽章被当成“绯红宝石”的粉色宝石（score 0.6005）；
        # 遮罩后只看露出的银边/珍珠，正确识别为“落日珍珠”（0.8920）。
        legacy_obj, legacy_score, _ = match(9, 6, "金色", None)
        self.assertIsNotNone(legacy_obj)
        self.assertEqual(legacy_obj.name, "绯红宝石")
        self.assertLess(legacy_score, 0.65)
        fixed_obj, fixed_score, fixed_second = match(9, 6, "金色", mask)
        self.assertIsNotNone(fixed_obj)
        self.assertEqual(fixed_obj.name, "落日珍珠")
        self.assertGreaterEqual(fixed_score, 0.85)
        self.assertGreater(fixed_score, fixed_second + 0.08)

        # r9c7：旧分数 0.6018 < 0.65（低置信），遮罩后 0.8498。
        legacy_obj, legacy_score, _ = match(9, 7, "金色", None)
        self.assertEqual(legacy_obj.name if legacy_obj else None, "猫丸秘制豚骨拉面")
        self.assertLess(legacy_score, 0.65)
        fixed_obj, fixed_score, _ = match(9, 7, "金色", mask)
        self.assertEqual(fixed_obj.name if fixed_obj else None, "猫丸秘制豚骨拉面")
        self.assertGreaterEqual(fixed_score, 0.83)

        # r6c1 / r9c9 / r15c9：旧分数 <0.60，直接认不出（item_name=None）。
        legacy_unknown = ((6, 1, "紫色"), (9, 9, "白色"), (15, 9, "紫色"))
        for row, col, color in legacy_unknown:
            with self.subTest(legacy_unknown=(row, col)):
                obj, score, _ = match(row, col, color, None)
                self.assertIsNone(obj)
                self.assertLess(score, 0.60)

        for row, col, color in (
            (6, 1, "紫色"),
            (9, 9, "白色"),
            (15, 9, "紫色"),
            (14, 0, "紫色"),
            (0, 9, "蓝色"),
            (15, 0, "蓝色"),
        ):
            with self.subTest(fixed=(row, col)):
                obj, score, _second = match(row, col, color, mask)
                self.assertIsNotNone(obj)
                if obj is None:
                    continue
                self.assertEqual(obj.name, OVERLAY_CELLS[(row, col)][0])
                self.assertGreaterEqual(score, 0.83)

    def test_synthetic_pink_badge_mislabels_without_mask_and_is_fixed_with_mask(self) -> None:
        """通用性：用真实模板 + 画上的粉色圆徽章合成卡片（与夹具坐标无关）。"""
        db = _cached_vendor_database()
        gold = db.candidates("金色", 1, 1)
        sunset = next(item for item in gold if item.name == "落日珍珠")
        crimson = next(item for item in gold if item.name == "绯红宝石")
        card, overlay = self._synthetic_cell(sunset)
        legacy_obj, _score, _ = vendor.match_item(
            card, 2, 2, 58, 58, gold, min_score=0.0, cell_size=56.29
        )
        self.assertIsNotNone(legacy_obj)
        # 徽章的粉色把“落日珍珠”误导成粉色宝石“绯红宝石”。
        self.assertEqual(legacy_obj.name, "绯红宝石")
        masked_obj, masked_score, _ = vendor.match_item(
            card, 2, 2, 58, 58, gold, min_score=0.0, cell_size=56.29,
            overlay_mask=overlay,
        )
        self.assertIsNotNone(masked_obj)
        self.assertEqual(masked_obj.name, "落日珍珠")
        self.assertGreaterEqual(masked_score, 0.90)
        # 对照：天然粉色宝石“绯红宝石”在不遮罩时仍能正常认出（不误伤普通匹配）。
        crimson_card, _ = self._synthetic_cell(crimson, paint=False)
        plain_obj, plain_score, _ = vendor.match_item(
            crimson_card, 2, 2, 58, 58, gold, min_score=0.0, cell_size=56.29
        )
        self.assertEqual(plain_obj.name if plain_obj else None, "绯红宝石")
        self.assertGreaterEqual(plain_score, 0.95)

    @staticmethod
    def _synthetic_cell(item, *, paint: bool = True) -> tuple[np.ndarray, np.ndarray]:
        """56×56 金色卡片 + 居中模板；paint=True 时在中心画一枚粉色圆徽章。"""
        shape, pad = 56, 2
        height = width = shape + 2 * pad
        img = np.zeros((height, width, 3), dtype=np.float32)
        for y in range(height):
            img[y, :] = (150 + 35 * y / height, 108 + 32 * y / height, 42 + 16 * y / height)
        img = img.clip(0, 255).astype(np.uint8)
        template = item.template_rgba
        rgb = template[:, :, :3][:, :, ::-1].astype(np.float32)
        alpha = template[:, :, 3:4].astype(np.float32) / 255.0
        th, tw = rgb.shape[:2]
        x0 = pad + (shape - tw) // 2
        y0 = pad + (shape - th) // 2
        img[y0:y0 + th, x0:x0 + tw] = (
            rgb * alpha + img[y0:y0 + th, x0:x0 + tw] * (1 - alpha)
        ).astype(np.uint8)
        overlay = np.zeros((height, width), dtype=bool)
        if paint:
            cx = cy = pad + shape // 2 + 1
            cv2.circle(img, (cx, cy), 16, (14, 10, 12), -1, lineType=cv2.LINE_AA)
            cv2.circle(img, (cx, cy), 14, (247, 69, 140), -1, lineType=cv2.LINE_AA)
            cv2.circle(img, (cx, cy), 10, (16, 10, 14), -1, lineType=cv2.LINE_AA)
            cv2.circle(img, (cx, cy), 8, (247, 69, 140), -1, lineType=cv2.LINE_AA)
            cv2.circle(img, (cx, cy), 3, (20, 20, 30), -1, lineType=cv2.LINE_AA)
            cv2.circle(overlay.view(np.uint8), (cx, cy), 18, 1, -1)
            overlay = overlay.astype(bool)
        return img, overlay


class SettlementGridExactTest(unittest.TestCase):
    """真实三页：严格 EXACT，57 件全部有身份，不靠降低阈值/反推。"""

    def test_settle_three_pages_exact_and_verified(self) -> None:
        result = _settle_result()
        self.assertTrue(result.complete)
        self.assertTrue(result.verified)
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
        self.assertFalse([item for item in result.items if item.item_id == 0])

        bridge: LegacyCatalogBridge = LegacyCatalogBridge.load_default()
        for (row, col), (name, value, quality) in OVERLAY_CELLS.items():
            with self.subTest(cell=(row, col)):
                item: GridItem = _find_item(result, row=row, col=col)
                lookup: CatalogLookup = bridge.lookup(name)
                catalog: CatalogItem | None = lookup.item
                self.assertIsNotNone(catalog)
                if catalog is None:
                    continue
                self.assertEqual(item.shape, GridShape(rows=1, cols=1))
                self.assertEqual(item.item_id, catalog.item_id)
                self.assertEqual(item.value, value)
                self.assertIs(item.quality, quality)
                self.assertIs(item.item_type, catalog.item_type)
        self.assertEqual(sum(_find_item(result, row=r, col=c).value for r, c in OVERLAY_CELLS), 23273)

    def test_one_yuan_off_is_still_mismatch_and_not_verified(self) -> None:
        changed = merge_grid_pages(
            _load_settle_pages(),
            system_estimate=12984510,
            buff=FieldBuff.DARK,
            round_no=6,
        )
        self.assertTrue(changed.complete)
        self.assertFalse(changed.verified)
        self.assertIs(changed.reconciliation.status, GridReconciliationStatus.MISMATCH)
        self.assertEqual(changed.reconciliation.lower_bound, 12984511)
        self.assertEqual(changed.reconciliation.delta, -1)
        self.assertEqual(len(changed.items), 57)
        self.assertTrue(any("对账不一致" in issue for issue in changed.issues))


@unittest.skipUnless(REAL_OCR_READY, "缺少 rapidocr 或真实截图夹具")
class SettlementAdapterAcceptanceTest(unittest.TestCase):
    """真实结算页 HUD（OCR）+ 三页网格 → adapter 默认 verified 门放行。"""

    read: ScreenRead
    grid: GridCaptureResult

    @classmethod
    def setUpClass(cls) -> None:
        cls.read = ReadOnlyInterpreter(RapidOcrReader()).interpret(
            load_new_shot("结算-网格-顶.png")
        )
        cls.grid = _settle_result()

    def test_default_verified_gate_accepts_and_maps_winner(self) -> None:
        read = self.read
        hud: SettlementHudObservation | None = read.settlement_hud
        self.assertIsNotNone(hud)
        if hud is None:
            return
        self.assertEqual(hud.issues, ())
        obs = settlement_observation_from_read(
            read, self.grid, self_name="爱愿妖精", expected_round=6
        )
        self.assertIs(obs.result, GameResult.SELF_WON)
        self.assertEqual(obs.winner_name, "爱愿妖精")
        self.assertEqual(obs.deal_price, 5_200_000)
        self.assertEqual(obs.actual_value, 12_984_511)
        self.assertEqual(obs.profit_loss, 7_784_511)
        self.assertEqual(obs.bonus, 0)
        self.assertEqual(len(obs.final_grid), 57)
        other = settlement_observation_from_read(
            read, self.grid, self_name="别的玩家", expected_round=6
        )
        self.assertIs(other.result, GameResult.OTHER_WON)

    def test_adapter_gate_still_rejects_unverified_grid(self) -> None:
        # 即使 HUD 与网格 system_estimate 一致，verified=False 仍被默认门拒绝
        # （对账差 1 元时 merge_grid_pages 会给 verified=False，见上面的精确性用例）。
        unverified = dataclasses.replace(self.grid, verified=False)
        with self.assertRaisesRegex(PerceptionAssemblyError, "对账校验"):
            settlement_observation_from_read(
                self.read, unverified, self_name="爱愿妖精", expected_round=6
            )


@unittest.skipUnless(REAL_OCR_READY, "缺少 rapidocr 或真实截图夹具")
class P4SettlementScreenshotsTest(unittest.TestCase):
    """P4 新拍的两张结算截图能否继续用于结算 HUD。"""

    after_skip: ScreenRead
    animating: ScreenRead

    @classmethod
    def setUpClass(cls) -> None:
        interp = ReadOnlyInterpreter(RapidOcrReader())
        cls.after_skip = interp.interpret(
            Image.open(P4_DIR / "拍卖结算-跳过动画后.png").convert("RGB")
        )
        cls.animating = interp.interpret(
            Image.open(P4_DIR / "拍卖结算-动画中.png").convert("RGB")
        )

    def _hud(self, read: ScreenRead) -> SettlementHudObservation:
        hud: SettlementHudObservation | None = read.settlement_hud
        self.assertIsNotNone(hud)
        if hud is None:
            raise AssertionError("期望 SettlementHudObservation")
        return hud

    def test_after_skipping_animation_hud_is_complete(self) -> None:
        read = self.after_skip
        self.assertIs(read.page.page, PageKind.AUCTION_SETTLEMENT)
        self.assertEqual(read.issues, ())
        hud = self._hud(read)
        self.assertEqual(hud.winner_name, "怡")
        self.assertEqual(hud.deal_price, 290_000)
        self.assertEqual(hud.actual_value, 212_974)
        self.assertEqual(hud.profit_loss, -77_026)
        self.assertEqual(hud.bonus, 7_702)
        self.assertEqual(hud.system_estimate, 212_974)
        self.assertEqual(hud.assets, 221_854_249)
        self.assertEqual(hud.assistant.value, "黑羽")
        self.assertEqual(hud.issues, ())

    def test_animating_settlement_hud_is_not_usable(self) -> None:
        read = self.animating
        self.assertIs(read.page.page, PageKind.AUCTION_SETTLEMENT)
        hud = self._hud(read)
        # 动画中：bonus 尚未显示（必须由 HUD 自身 issues 暴露，不得补 0 后当真值）。
        self.assertIn("bonus: 未读到", hud.issues)
        # 此时的 actual_value=当前估价=23,047 是动画临时值；跳过动画后最终为 212,974。
        self.assertEqual(hud.actual_value, 23_047)
        self.assertEqual(hud.profit_loss, -266_953)
        self.assertNotEqual(hud.actual_value, 212_974)


if __name__ == "__main__":
    unittest.main()
