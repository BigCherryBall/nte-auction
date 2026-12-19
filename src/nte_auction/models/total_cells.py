"""统一的总格数近似估算接口。

框架提供两个只读纯函数：``select_last_grid_item`` 按位置锚点选出末件，
``estimate_total_cells`` 用该末件的中心行估算总格数。精确的公开
``TotalCells`` 情报优先于本估算，调用方自行处理优先级。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING

from nte_auction.models.geometry import GRID_COLS, GRID_ROWS

if TYPE_CHECKING:
    from nte_auction.models.valuation.contracts import GridItem

DEFAULT_ESTIMATED_TOTAL_CELLS: int = 125
MIN_ESTIMATED_TOTAL_CELLS: int = 1
MAX_ESTIMATED_TOTAL_CELLS: int = GRID_ROWS * GRID_COLS


def _grid_item_anchor(item: GridItem) -> tuple[int, int]:
    """返回藏品的位置锚点：已知轮廓用左上角，只有展示格时用展示格。"""
    if item.pos is not None:
        return (item.pos.row, item.pos.col)
    if item.display is not None:
        return (item.display.row, item.display.col)
    raise ValueError("GridItem 必须提供 pos 或 display")


def select_last_grid_item(grid: Sequence[GridItem]) -> GridItem | None:
    """按位置锚点取最后一个藏品，不依赖传入列表的顺序。

    这只是位置排序后的“末件”，不代表真实生成顺序。空网格返回 ``None``。
    """
    if not grid:
        return None

    chosen: GridItem = grid[0]
    chosen_anchor: tuple[int, int] = _grid_item_anchor(chosen)
    for item in grid[1:]:
        anchor: tuple[int, int] = _grid_item_anchor(item)
        if anchor >= chosen_anchor:
            chosen = item
            chosen_anchor = anchor
    return chosen


def estimate_total_cells(last_item: GridItem | None) -> int:
    """用位置末件的中心行近似总格数，返回 ``[1, 250]``。

    - ``None``：没有可用观测，返回经验值 125。
    - 轮廓已知：中心行 = ``pos.row + shape.rows / 2``（单元格坐标从 0 起，
      单格中心在 ``row + 0.5``）。
    - 只有展示格：中心行 = ``display.row + 0.5``。
    - 返回 ``floor(10 × 中心行)``，并截断到 ``[1, 250]``。

    结果只是近似，不是精确的公开总格数。
    """
    if last_item is None:
        return DEFAULT_ESTIMATED_TOTAL_CELLS

    if last_item.shape is not None:
        if last_item.pos is None:
            raise ValueError("轮廓已知的 GridItem 缺少 pos")
        center_row: float = last_item.pos.row + last_item.shape.rows / 2.0
    else:
        if last_item.display is None:
            raise ValueError("轮廓未知的 GridItem 缺少 display")
        center_row = last_item.display.row + 0.5

    raw_value: int = math.floor(GRID_COLS * center_row)
    return max(
        MIN_ESTIMATED_TOTAL_CELLS,
        min(MAX_ESTIMATED_TOTAL_CELLS, raw_value),
    )
