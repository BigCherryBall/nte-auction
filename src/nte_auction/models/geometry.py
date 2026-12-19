"""网格几何基础类型（25 行 × 10 列）。"""

from __future__ import annotations

from dataclasses import dataclass

GRID_ROWS: int = 25
GRID_COLS: int = 10
MIN_SHAPE_SIZE: int = 1
MAX_SHAPE_SIZE: int = 5


@dataclass(frozen=True, slots=True)
class GridPos:
    """网格坐标：row 为行（0..24），col 为列（0..9）。"""

    row: int
    col: int

    def __post_init__(self) -> None:
        if not isinstance(self.row, int) or isinstance(self.row, bool):
            raise ValueError("GridPos.row 必须是 int")
        if not isinstance(self.col, int) or isinstance(self.col, bool):
            raise ValueError("GridPos.col 必须是 int")
        if not 0 <= self.row < GRID_ROWS:
            raise ValueError(f"GridPos.row 越界：{self.row}")
        if not 0 <= self.col < GRID_COLS:
            raise ValueError(f"GridPos.col 越界：{self.col}")


@dataclass(frozen=True, slots=True)
class GridShape:
    """藏品轮廓尺寸：rows 行高、cols 列宽（1..5）。"""

    rows: int
    cols: int

    def __post_init__(self) -> None:
        if not isinstance(self.rows, int) or isinstance(self.rows, bool):
            raise ValueError("GridShape.rows 必须是 int")
        if not isinstance(self.cols, int) or isinstance(self.cols, bool):
            raise ValueError("GridShape.cols 必须是 int")
        if not MIN_SHAPE_SIZE <= self.rows <= MAX_SHAPE_SIZE:
            raise ValueError(f"GridShape.rows 越界：{self.rows}")
        if not MIN_SHAPE_SIZE <= self.cols <= MAX_SHAPE_SIZE:
            raise ValueError(f"GridShape.cols 越界：{self.cols}")

    @property
    def cells(self) -> int:
        return self.rows * self.cols


# 轮廓的完整取值域：1..5 行列的笛卡尔积，共 25 种。
# 图鉴目前只有其中 20 种挂有藏品；全集用于 UI 选项、校验和未来新增藏品。
ALL_GRID_SHAPES: tuple[GridShape, ...] = tuple(
    GridShape(rows=rows, cols=cols)
    for rows in range(MIN_SHAPE_SIZE, MAX_SHAPE_SIZE + 1)
    for cols in range(MIN_SHAPE_SIZE, MAX_SHAPE_SIZE + 1)
)
