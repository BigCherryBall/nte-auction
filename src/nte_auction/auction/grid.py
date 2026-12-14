"""25×10 货舱网格 + "左上优先"贪心落位。

落位规则（据玩家观察）：每件刷新出来的藏品总是寻找最靠上、其次最靠左的空位。
本模块按行优先扫描实现该规则；是否与游戏完全一致，待用结算截图验证。
每行用位图（bitmask）存储占用，方便后面做上万粒子的批量模拟。
"""

from __future__ import annotations

from . import config


class Grid:
    def __init__(self, rows: int = config.GRID_ROWS, cols: int = config.GRID_COLS):
        self.rows = rows
        self.cols = cols
        self._row_masks = [0] * rows  # 第 y 行：bit x = 1 表示 (y,x) 已占用

    def fits(self, y: int, x: int, h: int, w: int) -> bool:
        """(y,x) 处能否放下 h 行 w 列（不越界、不与已占格重叠）。"""
        if y + h > self.rows or x + w > self.cols:
            return False
        m = ((1 << w) - 1) << x
        rm = self._row_masks
        for yy in range(y, y + h):
            if rm[yy] & m:
                return False
        return True

    def first_fit(self, h: int, w: int) -> tuple[int, int] | None:
        """行优先扫描：最靠上、其次最靠左的可放位置。"""
        for y in range(self.rows - h + 1):
            for x in range(self.cols - w + 1):
                if self.fits(y, x, h, w):
                    return (y, x)
        return None

    def place(self, h: int, w: int) -> tuple[int, int] | None:
        """落位并标记占用；放不下返回 None。"""
        pos = self.first_fit(h, w)
        if pos is not None:
            y, x = pos
            m = ((1 << w) - 1) << x
            for yy in range(y, y + h):
                self._row_masks[yy] |= m
        return pos

    def place_at(self, h: int, w: int, y: int, x: int) -> bool:
        """把 h×w 的矩形钉在 (y,x)（条件生成用的"结构性观测"）；放不下返回 False。"""
        if not self.fits(y, x, h, w):
            return False
        m = ((1 << w) - 1) << x
        for yy in range(y, y + h):
            self._row_masks[yy] |= m
        return True

    @property
    def free_cells(self) -> int:
        used = sum(bin(m).count("1") for m in self._row_masks)
        return self.rows * self.cols - used
