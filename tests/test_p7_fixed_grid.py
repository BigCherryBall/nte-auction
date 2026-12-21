"""P7 固定切片网格合并回归（2026-12-20 实机口径）。

用 23:01 的“小仓”真实采样帧（藏品全在第一页，中/底页几乎相同，MAD≈1.46）
锁定：信任已抓到的三页、固定切片直拼 566×1409、不再误报重复页；并锁定空仓
（三页全黑）不会抛异常/被防御判断拒绝。
"""

from __future__ import annotations

import math
import unittest
from pathlib import Path

from PIL import Image

from nte_auction.models.contracts import FieldBuff
from nte_auction.perception.grid import (
    GRID_CELL_SIZE,
    GRID_ORIGIN_X,
    GRID_ORIGIN_Y,
    GRID_SLICE_BOXES,
    GRID_STITCHED_BOX,
    GRID_VIEW_BOX,
    GridReconciliationStatus,
    merge_grid_pages,
)
from nte_auction.perception.observe import (
    load_observation_frame,
    merge_observed_grid,
)

FIXTURES: Path = Path(__file__).resolve().parent / "fixtures" / "p7_extra"


def _load(name: str) -> Image.Image:
    with Image.open(FIXTURES / name) as raw:
        return raw.convert("RGB")


class FixedGridMergeTests(unittest.TestCase):
    def test_slice_boxes_agree_with_grid_calibration(self) -> None:
        left = math.floor(GRID_ORIGIN_X)
        right = math.ceil(GRID_ORIGIN_X + 10 * GRID_CELL_SIZE) + 2
        top = round(GRID_ORIGIN_Y)
        ten_row_bottom = math.ceil(GRID_ORIGIN_Y + 10 * GRID_CELL_SIZE)
        top_bottom = round(GRID_ORIGIN_Y + 8 * GRID_CELL_SIZE) + 2
        middle_bottom = ten_row_bottom - 2
        bottom_top = round(GRID_ORIGIN_Y + 3 * GRID_CELL_SIZE)
        bottom_bottom = ten_row_bottom - 1
        self.assertEqual(
            GRID_SLICE_BOXES,
            (
                (left, top, right, top_bottom),
                (left, top, right, middle_bottom),
                (left, bottom_top, right, bottom_bottom),
            ),
        )

    def test_slice_boxes_are_the_566x1409_cross_seam_layout(self) -> None:
        self.assertEqual(
            GRID_SLICE_BOXES,
            (
                (1313, 212, 1879, 665),   # R1-R8, 566×453（含上缝 2px 行边界）
                (1313, 212, 1879, 774),   # R9-R18, 566×562（下边界收缩 2px）
                (1313, 381, 1879, 775),   # R19-R25, 566×394（下边界收缩 1px）
            ),
        )
        view = GRID_VIEW_BOX
        self.assertEqual(view, (1313, 212, 1879, 776))
        self.assertEqual((view[2] - view[0], view[3] - view[1]), (566, 564))
        stitched = GRID_STITCHED_BOX
        self.assertEqual(stitched, (1313, 212, 1879, 1621))
        self.assertEqual(
            (stitched[2] - stitched[0], stitched[3] - stitched[1]),
            (566, 1409),
        )

    def test_small_warehouse_with_identical_middle_bottom_is_accepted(self) -> None:
        pages = [
            _load("固定切片-小仓-顶.png"),
            _load("固定切片-小仓-中.png"),
            _load("固定切片-小仓-底.png"),
        ]
        result = merge_grid_pages(
            pages,
            system_estimate=30936,
            buff=FieldBuff.STANDARD,
            round_no=1,
            frame_ids=(11, 12, 13),
        )
        self.assertTrue(result.complete)
        self.assertTrue(result.verified)
        self.assertIs(result.reconciliation.status, GridReconciliationStatus.EXACT)
        self.assertEqual(result.reconciliation.lower_bound, 30936)
        self.assertEqual(result.reconciliation.delta, 0)
        self.assertEqual(len(result.items), 12)
        self.assertEqual(result.issues, ())
        self.assertEqual(
            [page.sampled_rows for page in result.pages],
            [
                tuple(range(0, 8)),
                tuple(range(8, 18)),
                tuple(range(18, 25)),
            ],
        )
        self.assertEqual([page.role.value for page in result.pages], ["top", "middle", "bottom"])
        self.assertEqual([page.frame_id for page in result.pages], [11, 12, 13])
        self.assertEqual(result.canvas.size, (1920, 1622))

    def test_empty_warehouse_is_trusted_not_rejected(self) -> None:
        # 极端情况（达芙不用道具）：三页可以什么都没有；不能因重复/无内容中止。
        black_pages = [Image.new("RGB", (1920, 1080), (0, 0, 0)) for _ in range(3)]
        result = merge_grid_pages(
            black_pages,
            system_estimate=0,
            buff=FieldBuff.STANDARD,
            round_no=1,
        )
        self.assertTrue(result.complete)
        self.assertFalse(result.verified)
        self.assertEqual(result.items, ())
        self.assertIs(
            result.reconciliation.status, GridReconciliationStatus.NO_ESTIMATE
        )
        self.assertEqual(
            result.issues,
            ("未读取当前估价（system_estimate=0），未对账，verified=False",),
        )

    def test_observed_grid_uses_fixed_slices_for_real_eye_path(self) -> None:
        frames = [
            load_observation_frame(
                FIXTURES / "固定切片-小仓-顶.png",
                frame_id=11,
                batch_id=7,
            ),
            load_observation_frame(
                FIXTURES / "固定切片-小仓-中.png",
                frame_id=12,
                batch_id=7,
            ),
            load_observation_frame(
                FIXTURES / "固定切片-小仓-底.png",
                frame_id=13,
                batch_id=7,
            ),
        ]
        result = merge_observed_grid(
            frames,
            system_estimate=30936,
            buff=FieldBuff.STANDARD,
            round_no=1,
        )
        self.assertTrue(result.complete)
        self.assertTrue(result.verified)
        self.assertEqual(len(result.items), 12)
        self.assertEqual(result.pages[1].sampled_rows, tuple(range(8, 18)))
        self.assertEqual(result.pages[0].sampled_rows, tuple(range(0, 8)))
        self.assertEqual(result.pages[2].sampled_rows, tuple(range(18, 25)))
        self.assertEqual(result.issues, ())


if __name__ == "__main__":
    unittest.main()
