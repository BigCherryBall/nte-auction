"""完整网格采集：三页对齐、整仓重建、旧识别结果转换与当前估价对账。

输入约定（本模块只处理已归一化图像，不负责截图/滚动/点击/OCR）：
- 恰好 3 张 1920×1080 RGB 页面，顺序固定为「滚到顶 / 中 / 底」；
- 首张绝对偏移 0；末张绝对偏移 ``(rows - view_rows) * cell_size``（滚动到底）；
- 中间页在 ``[5*cell_size, 10*cell_size]`` 内用上下两页重叠区的灰度平均绝对差
  在整像素候选上搜索，允许任意小数行、允许顶页与中页完全不重叠；
- 对齐后按 25 行画布逐行选取「完整包含该行且距视口上下边最远」的页做纵向
  亚像素重采样，再调用旧 ``vendor.grid_recognizer.recognize_frame(..., rows=25,
  refine=False)``，避免长图累计漂移。

结果语义（重要）：
- ``complete``：覆盖/结构完整——所有 25 行都被至少一页完整覆盖、三页有效、
  无截断/越界/轮廓重叠等结构问题。它**不等于**“识别全对”。
- ``reconciliation.status``：图鉴最低价下界与 ``system_estimate`` 的对账状态。
- ``verified``：仅当 ``complete=True``、``status == EXACT`` 且没有任何
  ``conversion.issues``（低置信/partial/shape 冲突等）时为 True。未读到当前估价
  （``system_estimate == 0``）不算 verified；结算画面那种 1×1 勾选遮罩导致的
  MISMATCH 也不能放行。

对账下界（沿用 perception/README §4.3）：
- 已知身份：图鉴 ``value``；``GOLD_DOUBLE`` 时金色 ×2，``PURPLE_DOUBLE`` 时紫色 ×2；
- 只有形状+品质：同品质同形状最低价（再按品质应用倍率）；
- 只有形状（灰轮廓）：同形状任意品质最低价（品质未知，不应用倍率）；
- 只有品质（display 展示格）：该品质全图鉴最低价（再按品质应用倍率）；
- 无可算值：跳过并记录，令对账状态为 ``INCOMPLETE``（不精确对账）。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum
from functools import lru_cache
from typing import TYPE_CHECKING

import numpy as np
from PIL import Image
from numpy.typing import NDArray

from nte_auction.models.catalog import (
    UNKNOWN_ITEM_ID,
    UNKNOWN_VALUE,
    CatalogItem,
    ItemType,
    Quality,
)
from nte_auction.models.contracts import MAX_ROUND, FieldBuff
from nte_auction.models.geometry import (
    GRID_COLS,
    GRID_ROWS,
    MAX_SHAPE_SIZE,
    GridPos,
    GridShape,
)
from nte_auction.models.valuation.contracts import (
    UNKNOWN_SYSTEM_ESTIMATE,
    GridItem,
)
from nte_auction.perception.catalog_bridge import (
    CatalogBridgeError,
    CatalogLookup,
    LegacyCatalogBridge,
    MinValueResult,
    quality_from_vendor_text,
)

if TYPE_CHECKING:
    from nte_auction.perception.vendor.grid_recognizer import (
        ItemDatabase,
        RecognizedItem,
    )

# ── 1920×1080 基准网格（已在新旧 1080p 截图上验证） ────────────────────────
DEFAULT_ORIGIN_X: float = 1313.86
DEFAULT_ORIGIN_Y: float = 212.25
DEFAULT_CELL_SIZE: float = 56.29
DEFAULT_COLS: int = GRID_COLS
DEFAULT_ROWS: int = GRID_ROWS
DEFAULT_VIEW_ROWS: int = 10

EXPECTED_PAGE_COUNT: int = 3
PAGE_WIDTH: int = 1920
PAGE_HEIGHT: int = 1080
PAGE_MODE: str = "RGB"

# 对齐/覆盖阈值（像素；均以 1920×1080 网格区域为基准）
EDGE_MARGIN_RATIO: float = 0.45          # 重叠区两端各让开约 0.45 格，避开视口边缘残行
MIN_OVERLAP_SPAN_RATIO: float = 0.5      # 修剪后不足半格的重叠段不修剪，直接整段参与加权
ALIGNMENT_MAX_MEAN_ABS_DIFF: float = 12.0  # 中间页最佳对齐的平均灰度差上限（旧≈3.2 新≈7.5 结算≈4.6）
DUPLICATE_PAGE_MAX_MEAN_ABS_DIFF: float = 2.0  # 两页灰度平均差低于此值视为重复页（未滚动）
COVERAGE_TOLERANCE_PX: float = 1.0       # 行完整可见的边界容差（抵消亚像素取整/截图抖动）
CANVAS_X_PAD_PX: int = 8                 # 画布只画网格列区域，左右各留少量模板匹配 ROI 余量
LOW_CONFIDENCE_IDENTITY_SCORE: float = 0.65  # 低于此分的已匹配身份只记 issue，不静默丢弃


# ── 错误/几何 ────────────────────────────────────────────────────────────────


class GridCaptureError(ValueError):
    """网格采集输入/结构错误（可被调用方捕获后转成结果型失败）。"""


@dataclass(frozen=True, slots=True)
class GridGeometry:
    """1920×1080 基准下的整仓网格几何。"""

    origin_x: float = DEFAULT_ORIGIN_X
    origin_y: float = DEFAULT_ORIGIN_Y
    cell_size: float = DEFAULT_CELL_SIZE
    cols: int = DEFAULT_COLS
    rows: int = DEFAULT_ROWS
    view_rows: int = DEFAULT_VIEW_ROWS

    def __post_init__(self) -> None:
        for label, value in (
            ("origin_x", self.origin_x),
            ("origin_y", self.origin_y),
            ("cell_size", self.cell_size),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise GridCaptureError(f"GridGeometry.{label} 必须是数字：{value!r}")
            if not math.isfinite(float(value)) or float(value) < 0.0:
                raise GridCaptureError(f"GridGeometry.{label} 必须是非负有限数：{value!r}")
        if self.cell_size <= 0.0:
            raise GridCaptureError("GridGeometry.cell_size 必须大于 0")
        for label, value in (
            ("cols", self.cols),
            ("rows", self.rows),
            ("view_rows", self.view_rows),
        ):
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                raise GridCaptureError(f"GridGeometry.{label} 必须是正整数：{value!r}")
        if self.view_rows > self.rows:
            raise GridCaptureError("GridGeometry.view_rows 不能大于 rows")

    @property
    def view_height_px(self) -> float:
        return self.view_rows * self.cell_size

    @property
    def bottom_offset_px(self) -> float:
        return (self.rows - self.view_rows) * self.cell_size

    @property
    def canvas_height_px(self) -> int:
        return int(math.ceil(self.origin_y + self.rows * self.cell_size)) + 2


DEFAULT_GRID: GridGeometry = GridGeometry()


# ── 枚举 ─────────────────────────────────────────────────────────────────────


class GridPageRole(Enum):
    """三页固定顺序中的页面角色。"""

    TOP = "top"
    MIDDLE = "middle"
    BOTTOM = "bottom"


class GridReconciliationStatus(Enum):
    """整仓对账状态。"""

    EXACT = "exact"
    MISMATCH = "mismatch"
    NO_ESTIMATE = "no_estimate"
    INCOMPLETE = "incomplete"


_PAGE_ROLES = (GridPageRole.TOP, GridPageRole.MIDDLE, GridPageRole.BOTTOM)


# ── 数据模型 ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class GridPageObservation:
    """单页观测：来源、对齐偏移、覆盖/取样行与统计。

    ``valid=False`` 时（重复页/对齐失败/锚点冲突）偏移字段固定为 0 且无意义，
    应以 ``issues`` 与 ``fully_visible_rows=()`` 为准，不应信任其页面内容。
    """

    page_index: int
    role: GridPageRole
    abs_offset_px: float
    abs_start_row: float
    fully_visible_rows: tuple[int, ...]
    frame_id: int = 0
    has_frame_id: bool = False
    valid: bool = True
    alignment_diff: float = 0.0
    alignment_pieces: int = 0
    sampled_rows: tuple[int, ...] = ()
    issues: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.page_index, int) or isinstance(self.page_index, bool):
            raise GridCaptureError(f"GridPageObservation.page_index 必须是 int：{self.page_index!r}")
        if not isinstance(self.role, GridPageRole):
            raise GridCaptureError(f"GridPageObservation.role 非法：{self.role!r}")
        if not isinstance(self.abs_offset_px, (int, float)) or isinstance(self.abs_offset_px, bool):
            raise GridCaptureError("GridPageObservation.abs_offset_px 必须是数字")
        if not math.isfinite(float(self.abs_offset_px)) or float(self.abs_offset_px) < 0.0:
            raise GridCaptureError("GridPageObservation.abs_offset_px 必须是非负有限数")
        if not isinstance(self.abs_start_row, (int, float)) or isinstance(self.abs_start_row, bool):
            raise GridCaptureError("GridPageObservation.abs_start_row 必须是数字")
        if not math.isfinite(float(self.abs_start_row)) or float(self.abs_start_row) < 0.0:
            raise GridCaptureError("GridPageObservation.abs_start_row 必须是非负有限数")
        for label, rows in (
            ("fully_visible_rows", self.fully_visible_rows),
            ("sampled_rows", self.sampled_rows),
        ):
            if not isinstance(rows, tuple):
                raise GridCaptureError(f"GridPageObservation.{label} 必须是 tuple")
            for row in rows:
                if not isinstance(row, int) or isinstance(row, bool) or row < 0:
                    raise GridCaptureError(f"GridPageObservation.{label} 含非法行号：{row!r}")
            if list(rows) != sorted(set(rows)):
                raise GridCaptureError(f"GridPageObservation.{label} 必须升序且不重复")
        if not isinstance(self.frame_id, int) or isinstance(self.frame_id, bool):
            raise GridCaptureError("GridPageObservation.frame_id 必须是 int")
        if not isinstance(self.has_frame_id, bool) or not isinstance(self.valid, bool):
            raise GridCaptureError("GridPageObservation 的 bool 字段类型非法")
        if not isinstance(self.alignment_diff, (int, float)) or isinstance(self.alignment_diff, bool):
            raise GridCaptureError("GridPageObservation.alignment_diff 必须是数字")
        if not math.isfinite(float(self.alignment_diff)) or float(self.alignment_diff) < 0.0:
            raise GridCaptureError("GridPageObservation.alignment_diff 必须是非负有限数")
        if not isinstance(self.alignment_pieces, int) or isinstance(self.alignment_pieces, bool):
            raise GridCaptureError("GridPageObservation.alignment_pieces 必须是 int")
        if not isinstance(self.issues, tuple):
            raise GridCaptureError("GridPageObservation.issues 必须是 tuple")


@dataclass(frozen=True, slots=True)
class GridReconciliation:
    """整仓最低价下界与当前估价的对账结果。

    ``delta = system_estimate - lower_bound``（始终为有符号整数；NO_ESTIMATE /
    INCOMPLETE 时仅供参考）。``lower_bound = known_value + unknown_value``。
    ``uncounted_items > 0`` 表示有藏品无法按规则算出价值，此时 lower_bound 只是
    可计价部分的下界，对账状态为 INCOMPLETE。
    """

    status: GridReconciliationStatus
    system_estimate: int
    lower_bound: int
    delta: int
    detail: str
    known_value: int = 0
    unknown_value: int = 0
    counted_items: int = 0
    uncounted_items: int = 0
    uncounted_reasons: tuple[str, ...] = ()
    known_items: int = 0
    estimated_items: int = 0
    buffed_items: int = 0
    buff: FieldBuff | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.status, GridReconciliationStatus):
            raise GridCaptureError(f"GridReconciliation.status 非法：{self.status!r}")
        for label, value in (
            ("system_estimate", self.system_estimate),
            ("lower_bound", self.lower_bound),
            ("counted_items", self.counted_items),
            ("uncounted_items", self.uncounted_items),
            ("known_items", self.known_items),
            ("estimated_items", self.estimated_items),
            ("buffed_items", self.buffed_items),
            ("known_value", self.known_value),
            ("unknown_value", self.unknown_value),
        ):
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise GridCaptureError(f"GridReconciliation.{label} 必须是非负 int：{value!r}")
        if not isinstance(self.delta, int) or isinstance(self.delta, bool):
            raise GridCaptureError("GridReconciliation.delta 必须是 int")
        if not isinstance(self.detail, str):
            raise GridCaptureError("GridReconciliation.detail 必须是 str")
        if self.buff is not None and not isinstance(self.buff, FieldBuff):
            raise GridCaptureError(f"GridReconciliation.buff 非法：{self.buff!r}")


@dataclass(frozen=True, slots=True)
class GridCaptureResult:
    """一次完整网格采集的结果（可直接交给适配器做是否放行的判断）。

    - ``complete``：覆盖/结构完整（25 行全覆盖、三页有效、无截断/越界/重叠）；
      不等于识别全对（低置信度匹配仍可能出现在完整结果里并记 issue）；
    - ``verified``：仅 ``complete=True``、``reconciliation.status is EXACT`` 且
      ``conversion.issues`` 为空时为 True（低置信/partial/shape 冲突不放行）。
      NO_ESTIMATE / MISMATCH / INCOMPLETE 一律不 verified，适配器默认不得放行；
    - ``canvas``：重建的 25 行调试画布，不参与相等比较；``layout`` 为所用网格几何。
    """

    items: tuple[GridItem, ...]
    pages: tuple[GridPageObservation, ...]
    complete: bool
    verified: bool
    reconciliation: GridReconciliation
    issues: tuple[str, ...]
    round_no: int = 0
    system_estimate: int = 0
    buff: FieldBuff | None = None
    layout: GridGeometry = DEFAULT_GRID
    canvas: Image.Image | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True, slots=True)
class GridCoverage:
    """行覆盖检查结果：每页完整可见行、总覆盖行、缺失行。"""

    covered_rows: tuple[int, ...]
    missing_rows: tuple[int, ...]
    per_page_rows: tuple[tuple[int, ...], ...]

    @property
    def complete(self) -> bool:
        return not self.missing_rows


@dataclass(frozen=True, slots=True)
class RecognizedBlock:
    """旧识别器 ``RecognizedItem`` 的已校验轻量 DTO（用于纯转换函数与单测）。

    字段与 vendor ``RecognizedItem`` 一致；x/y 为网格列/行，w/h 为列宽/行高。
    x/y 越界或形状超限不在这里抛，而是由 ``grid_items_from_recognized`` 记 issue
    并保守跳过（便于表达“越界/矛盾”）。
    """

    x: int
    y: int
    w: int
    h: int
    color: str | None = None
    item_name: str | None = None
    score: float = 0.0
    truncated: bool = False
    partial: bool = False
    no_shape: bool = False
    cut: str = ""

    def __post_init__(self) -> None:
        for label, value in (("x", self.x), ("y", self.y), ("w", self.w), ("h", self.h)):
            if not isinstance(value, int) or isinstance(value, bool):
                raise GridCaptureError(f"RecognizedBlock.{label} 必须是 int：{value!r}")
        if self.x < 0 or self.y < 0 or self.w <= 0 or self.h <= 0:
            raise GridCaptureError(
                f"RecognizedBlock 需要 x,y>=0 且 w,h>=1：({self.x},{self.y},{self.w},{self.h})"
            )
        if self.color is not None and not isinstance(self.color, str):
            raise GridCaptureError(f"RecognizedBlock.color 必须是 str|None：{self.color!r}")
        if self.item_name is not None and not isinstance(self.item_name, str):
            raise GridCaptureError(f"RecognizedBlock.item_name 必须是 str|None：{self.item_name!r}")
        if isinstance(self.score, bool) or not isinstance(self.score, (int, float)):
            raise GridCaptureError(f"RecognizedBlock.score 必须是数字：{self.score!r}")
        if not math.isfinite(float(self.score)):
            raise GridCaptureError(f"RecognizedBlock.score 必须是有限数：{self.score!r}")
        for label, value in (
            ("truncated", self.truncated),
            ("partial", self.partial),
            ("no_shape", self.no_shape),
        ):
            if not isinstance(value, bool):
                raise GridCaptureError(f"RecognizedBlock.{label} 必须是 bool：{value!r}")
        if self.cut not in ("", "top", "bottom", "both"):
            raise GridCaptureError(f"RecognizedBlock.cut 非法：{self.cut!r}")


@dataclass(frozen=True, slots=True)
class GridItemConversion:
    """``RecognizedBlock`` 列表 → ``GridItem`` 列表的转换结果。"""

    items: tuple[GridItem, ...]
    issues: tuple[str, ...]
    complete: bool
    truncated_count: int = 0
    skipped_count: int = 0
    shape_mismatch_count: int = 0
    unresolved_identity_count: int = 0
    low_confidence_count: int = 0
    partial_count: int = 0


@dataclass(frozen=True, slots=True)
class _MiddleAlignment:
    """中间页对齐诊断（内部）。"""

    valid: bool
    offset_px: float
    mean_abs_diff: float
    pieces: int
    total_weight: int
    issues: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _ItemValuation:
    """单件藏品的最低价值判定（内部）。"""

    countable: bool
    value: int = 0
    known: bool = False
    buffed: bool = False
    reason: str = ""


# ── 输入校验与缓存 ───────────────────────────────────────────────────────────


@lru_cache(maxsize=1)
def _cached_bridge() -> LegacyCatalogBridge:
    return LegacyCatalogBridge.load_default()


@lru_cache(maxsize=1)
def _cached_vendor_database() -> ItemDatabase:
    from nte_auction.perception.catalog_bridge import create_vendor_database

    return create_vendor_database()


def _validate_bridge(bridge: LegacyCatalogBridge | None) -> LegacyCatalogBridge:
    if bridge is None:
        return _cached_bridge()
    if not isinstance(bridge, LegacyCatalogBridge):
        raise GridCaptureError(f"bridge 必须是 LegacyCatalogBridge：{bridge!r}")
    return bridge


def _validate_layout(layout: GridGeometry) -> None:
    if not isinstance(layout, GridGeometry):
        raise GridCaptureError(f"layout 必须是 GridGeometry：{layout!r}")
    if layout.cols != GRID_COLS or layout.rows != GRID_ROWS:
        raise GridCaptureError(
            f"仅支持 {GRID_COLS} 列×{GRID_ROWS} 行的整仓网格，实际 cols={layout.cols},rows={layout.rows}"
        )
    if layout.view_rows != DEFAULT_VIEW_ROWS:
        raise GridCaptureError(
            f"完整网格采集要求每次可视 {DEFAULT_VIEW_ROWS} 行，实际 view_rows={layout.view_rows}"
        )
    right: float = layout.origin_x + layout.cols * layout.cell_size
    bottom: float = layout.origin_y + layout.view_rows * layout.cell_size
    if right > float(PAGE_WIDTH) + 1e-6 or bottom > float(PAGE_HEIGHT) + 1e-6:
        raise GridCaptureError(
            f"网格几何超出 {PAGE_WIDTH}×{PAGE_HEIGHT} 画面：right={right:.2f},bottom={bottom:.2f}"
        )


def _validate_system_estimate(system_estimate: int) -> None:
    if (
        not isinstance(system_estimate, int)
        or isinstance(system_estimate, bool)
        or system_estimate < 0
    ):
        raise GridCaptureError(f"system_estimate 必须是非负 int：{system_estimate!r}")


def _validate_buff(buff: FieldBuff | None) -> None:
    if buff is not None and not isinstance(buff, FieldBuff):
        raise GridCaptureError(f"buff 必须是 FieldBuff|None：{buff!r}")


def _validate_round_no(round_no: int) -> None:
    if not isinstance(round_no, int) or isinstance(round_no, bool) or not 0 <= round_no <= MAX_ROUND:
        raise GridCaptureError(f"round_no 必须是 0..{MAX_ROUND} 的 int：{round_no!r}")


def _validate_frame_ids(frame_ids: Sequence[int]) -> tuple[int, ...]:
    if frame_ids is None or isinstance(frame_ids, (str, bytes)):
        raise GridCaptureError("frame_ids 必须是 int 序列")
    try:
        values: tuple[int, ...] = tuple(frame_ids)
    except TypeError as exc:
        raise GridCaptureError(f"frame_ids 必须是 int 序列：{frame_ids!r}") from exc
    if len(values) not in (0, EXPECTED_PAGE_COUNT):
        raise GridCaptureError(
            f"frame_ids 长度必须为 0 或 {EXPECTED_PAGE_COUNT}（与 3 页一一对应），实际 {len(values)}"
        )
    for frame_id in values:
        if not isinstance(frame_id, int) or isinstance(frame_id, bool):
            raise GridCaptureError(f"frame_ids 元素必须是 int：{frame_id!r}")
    return values


def _validate_pages(pages: Sequence[Image.Image]) -> tuple[Image.Image, ...]:
    if isinstance(pages, (str, bytes)):
        raise GridCaptureError("pages 必须是 PIL.Image 的三页序列")
    try:
        page_count: int = len(pages)
    except TypeError as exc:
        raise GridCaptureError("pages 必须是可求长度的 PIL.Image 序列") from exc
    if page_count != EXPECTED_PAGE_COUNT:
        raise GridCaptureError(
            f"完整网格采集需要恰好 {EXPECTED_PAGE_COUNT} 页（顶/中/底），实际 {page_count} 张；"
            "缺页无法保证覆盖完整，不做猜测"
        )
    validated: list[Image.Image] = []
    for index, page in enumerate(pages):
        if not isinstance(page, Image.Image):
            raise GridCaptureError(f"第 {index + 1} 页不是 PIL.Image：{type(page).__name__}")
        if page.mode != PAGE_MODE:
            raise GridCaptureError(
                f"第 {index + 1} 页必须是 {PAGE_MODE} 模式，实际 {page.mode}；请先显式 convert('RGB')"
            )
        if page.size != (PAGE_WIDTH, PAGE_HEIGHT):
            raise GridCaptureError(
                f"第 {index + 1} 页必须是 {PAGE_WIDTH}×{PAGE_HEIGHT}，实际 {page.width}×{page.height}；"
                "请先按 1920×1080 归一化/裁剪"
            )
        validated.append(page)
    return tuple(validated)


def _validate_single_page(page: Image.Image) -> Image.Image:
    if not isinstance(page, Image.Image):
        raise GridCaptureError(f"page 不是 PIL.Image：{type(page).__name__}")
    if page.mode != PAGE_MODE:
        raise GridCaptureError(f"page 必须是 {PAGE_MODE} 模式，实际 {page.mode}；请先显式 convert('RGB')")
    if page.size != (PAGE_WIDTH, PAGE_HEIGHT):
        raise GridCaptureError(
            f"page 必须是 {PAGE_WIDTH}×{PAGE_HEIGHT}，实际 {page.width}×{page.height}"
        )
    return page


# ── 覆盖检查 ─────────────────────────────────────────────────────────────────


def _fully_visible_rows(offset_px: float, layout: GridGeometry) -> tuple[int, ...]:
    """该页（给定绝对偏移）完整覆盖的行号；边缘允许 ``COVERAGE_TOLERANCE_PX`` 误差。"""
    rows: list[int] = []
    view_end: float = offset_px + layout.view_height_px
    for row in range(layout.rows):
        row_top: float = row * layout.cell_size
        row_bottom: float = (row + 1) * layout.cell_size
        if row_top >= offset_px - COVERAGE_TOLERANCE_PX and row_bottom <= view_end + COVERAGE_TOLERANCE_PX:
            rows.append(row)
    return tuple(rows)


def evaluate_grid_coverage(
    offsets_px: Sequence[float],
    layout: GridGeometry = DEFAULT_GRID,
    valid_pages: Sequence[bool] | None = None,
) -> GridCoverage:
    """纯覆盖检查：给定各页绝对偏移（像素）与有效标记，返回缺失行。

    无页面/无效页的行即为缺失行；调用方不得把 ``complete=False`` 当完整网格。
    """
    if not isinstance(layout, GridGeometry):
        raise GridCaptureError(f"layout 必须是 GridGeometry：{layout!r}")
    offsets: list[float] = []
    for offset in offsets_px:
        if isinstance(offset, bool) or not isinstance(offset, (int, float)):
            raise GridCaptureError(f"offsets_px 元素必须是数字：{offset!r}")
        if not math.isfinite(float(offset)) or float(offset) < 0.0:
            raise GridCaptureError(f"offsets_px 元素必须是非负有限数：{offset!r}")
        offsets.append(float(offset))
    flags: list[bool]
    if valid_pages is None:
        flags = [True] * len(offsets)
    else:
        flags = list(valid_pages)
        if len(flags) != len(offsets):
            raise GridCaptureError("valid_pages 长度必须与 offsets_px 一致")
        for flag in flags:
            if not isinstance(flag, bool):
                raise GridCaptureError(f"valid_pages 元素必须是 bool：{flag!r}")
    per_page_rows: list[tuple[int, ...]] = []
    covered: set[int] = set()
    for index, offset in enumerate(offsets):
        rows: tuple[int, ...] = _fully_visible_rows(offset, layout) if flags[index] else ()
        per_page_rows.append(rows)
        covered.update(rows)
    covered_rows: tuple[int, ...] = tuple(r for r in range(layout.rows) if r in covered)
    missing_rows: tuple[int, ...] = tuple(r for r in range(layout.rows) if r not in covered)
    return GridCoverage(
        covered_rows=covered_rows,
        missing_rows=missing_rows,
        per_page_rows=tuple(per_page_rows),
    )


def _format_rows(rows: Sequence[int]) -> str:
    return ", ".join(str(row) for row in rows)


# ── 转换：RecognizedBlock → GridItem ─────────────────────────────────────────


def _grid_item_sort_key(item: GridItem) -> tuple[int, int, int]:
    if item.pos is not None:
        return (item.pos.row, item.pos.col, 0)
    if item.display is not None:
        return (item.display.row, item.display.col, 1)
    raise GridCaptureError("GridItem 既无 pos 也无 display，无法排序")


def _item_position_label(item: GridItem) -> str:
    base: str
    if item.pos is not None:
        base = f"pos(row={item.pos.row},col={item.pos.col})"
    elif item.display is not None:
        base = f"display(row={item.display.row},col={item.display.col})"
    else:
        base = "pos=?,display=?"
    if item.shape is not None:
        return f"{base}, shape(rows={item.shape.rows},cols={item.shape.cols})"
    return f"{base}, shape=None"


def grid_items_from_recognized(
    blocks: Sequence[RecognizedBlock],
    bridge: LegacyCatalogBridge | None = None,
    layout: GridGeometry = DEFAULT_GRID,
    *,
    low_confidence_threshold: float = LOW_CONFIDENCE_IDENTITY_SCORE,
) -> GridItemConversion:
    """把旧识别块转换成 ``GridItem``，并做形状/身份/重叠/越界检查（纯函数）。

    规则：
    - 截断块（``truncated=True``）不输出为完整藏品，记 issue 并令 complete=False；
    - 灰轮廓（color=None）→ ``pos+shape``；彩色无身份 → ``pos+shape+quality``；
    - ``no_shape=True`` 的 1×1 彩色块 → ``display+quality``（绝不当作 1×1 藏品）；
    - 已知身份 → ``catalog.item_id/value/quality/item_type``，shape 用**检测到的**
      w/h（rows=h, cols=w），与图鉴方向不一致时记 issue 但不覆盖占格；
    - 输出按 (row, col) 稳定排序；轮廓重叠/越界/非法 no_shape 令 complete=False。
    """
    if not isinstance(layout, GridGeometry):
        raise GridCaptureError(f"layout 必须是 GridGeometry：{layout!r}")
    if isinstance(low_confidence_threshold, bool) or not isinstance(
        low_confidence_threshold, (int, float)
    ):
        raise GridCaptureError("low_confidence_threshold 必须是数字")
    effective_bridge: LegacyCatalogBridge = _validate_bridge(bridge)

    issues: list[str] = []
    collected: list[GridItem] = []
    truncated_count: int = 0
    skipped_count: int = 0
    shape_mismatch_count: int = 0
    unresolved_identity_count: int = 0
    low_confidence_count: int = 0
    partial_count: int = 0
    structural_ok: bool = True

    for block in blocks:
        if not isinstance(block, RecognizedBlock):
            raise GridCaptureError(
                f"grid_items_from_recognized 仅接受 RecognizedBlock：{block!r}"
            )
        label: str = f"块(x={block.x}, y={block.y}, {block.w}×{block.h})"
        if block.truncated:
            truncated_count += 1
            structural_ok = False
            issues.append(
                f"{label} 被页边缘截断（cut={block.cut or '未知'}），未输出为完整藏品"
            )
            continue
        if (
            block.x < 0
            or block.y < 0
            or block.w > MAX_SHAPE_SIZE
            or block.h > MAX_SHAPE_SIZE
            or block.x + block.w > layout.cols
            or block.y + block.h > layout.rows
        ):
            skipped_count += 1
            structural_ok = False
            issues.append(
                f"{label} 越界或尺寸超过 {MAX_SHAPE_SIZE}×{MAX_SHAPE_SIZE}，已跳过（不构造 GridItem）"
            )
            continue
        shape: GridShape = GridShape(rows=block.h, cols=block.w)
        pos: GridPos = GridPos(row=block.y, col=block.x)

        if block.color is None:
            if block.item_name:
                issues.append(
                    f"{label} 是灰轮廓却带模板名 {block.item_name!r}，忽略身份，仅输出形状"
                )
            collected.append(GridItem(pos=pos, shape=shape))
            continue

        try:
            quality: Quality = quality_from_vendor_text(block.color)
        except CatalogBridgeError as exc:
            skipped_count += 1
            structural_ok = False
            issues.append(f"{label} 颜色文字无法识别（{block.color!r}）：{exc}；已跳过")
            continue

        if block.no_shape:
            if block.w != 1 or block.h != 1:
                structural_ok = False
                issues.append(
                    f"{label} no_shape=True 但尺寸不是 1×1；按轮廓未知的展示格保守输出"
                    f"（display=({block.y},{block.x}), quality={quality.value}）"
                )
            elif block.item_name:
                issues.append(
                    f"{label} no_shape=True 却带模板名 {block.item_name!r}；以 display 展示格为准，忽略身份"
                )
            collected.append(GridItem(display=pos, quality=quality))
            continue

        name: str = block.item_name.strip() if block.item_name is not None else ""
        if not name:
            collected.append(GridItem(pos=pos, shape=shape, quality=quality))
            continue

        lookup: CatalogLookup = effective_bridge.lookup(name)
        mapped: CatalogItem | None = lookup.item
        if mapped is None:
            unresolved_identity_count += 1
            issues.append(
                f"{label} 模板身份 {name!r} 无法桥接到新图鉴；保守降级为形状+品质"
                f"（quality={quality.value}），不输出虚假 item_id"
            )
            collected.append(GridItem(pos=pos, shape=shape, quality=quality))
            continue

        if mapped.shape != shape:
            shape_mismatch_count += 1
            legacy_note: str = ""
            if lookup.legacy_shape is not None:
                legacy_note = (
                    f"，旧缓存尺寸按新口径 rows={lookup.legacy_shape.rows},"
                    f"cols={lookup.legacy_shape.cols}"
                )
            issues.append(
                f"{label} 身份 {name!r} -> {mapped.name!r} 形状不一致"
                f"（shape_matches={lookup.shape_matches}）：检测 rows={shape.rows},cols={shape.cols}；"
                f"新图鉴 rows={mapped.shape.rows},cols={mapped.shape.cols}{legacy_note}；"
                "按检测形状输出，不用图鉴 shape 覆盖占格"
            )
        elif not lookup.shape_matches:
            shape_mismatch_count += 1
            issues.append(
                f"{label} 身份 {name!r} -> {mapped.name!r} 图鉴桥形状不一致"
                f"（shape_matches=False）：检测形状与图鉴一致"
                f"（rows={shape.rows},cols={shape.cols}），但旧缓存形状方向不同；按检测形状输出"
            )
        for bridge_issue in lookup.issues:
            if "形状方向不一致" in bridge_issue and mapped.shape != shape:
                continue
            issues.append(f"{label} 图鉴桥提示：{bridge_issue}")

        if mapped.quality is not quality:
            issues.append(
                f"{label} 颜色品质 {quality.value} 与图鉴 {mapped.quality.value} 不一致，"
                "以图鉴品质为准"
            )
        if block.score < float(low_confidence_threshold):
            low_confidence_count += 1
            issues.append(
                f"低置信度身份匹配：{label} 模板名 {name!r} -> {mapped.name!r}"
                f"（score={block.score:.3f} < {float(low_confidence_threshold):.2f}）；"
                "已按图鉴身份计入，结算勾选/遮罩覆盖场景需谨慎（不得仅凭估价反推身份）"
            )
        if block.partial:
            partial_count += 1
            issues.append(f"{label} 由局部可见区域推断（partial=True），按完整藏品输出")

        collected.append(
            GridItem(
                pos=pos,
                shape=shape,
                item_id=mapped.item_id,
                value=mapped.value,
                quality=mapped.quality,
                item_type=mapped.item_type,
            )
        )

    sorted_items: tuple[GridItem, ...] = tuple(sorted(collected, key=_grid_item_sort_key))

    # 仅对形状已知(pos+shape)的藏品做占格重叠检查；display 展示格允许落在其他
    # 藏品的轮廓内（它本来就是“未知大件内部的一格”）。
    occupied: dict[tuple[int, int], GridItem] = {}
    for item in sorted_items:
        if item.pos is None or item.shape is None:
            continue
        conflict_cells: list[str] = []
        for dr in range(item.shape.rows):
            for dc in range(item.shape.cols):
                cell: tuple[int, int] = (item.pos.row + dr, item.pos.col + dc)
                owner: GridItem | None = occupied.get(cell)
                if owner is not None:
                    conflict_cells.append(f"({cell[0]},{cell[1]})")
                else:
                    occupied[cell] = item
        if conflict_cells:
            structural_ok = False
            issues.append(
                f"藏品轮廓重叠：{_item_position_label(item)} 与已占格冲突 "
                f"{', '.join(conflict_cells[:5])}（共 {len(conflict_cells)} 格）；"
                "重叠区域不可靠，对账按 INCOMPLETE 保守处理"
            )

    return GridItemConversion(
        items=sorted_items,
        issues=tuple(issues),
        complete=structural_ok,
        truncated_count=truncated_count,
        skipped_count=skipped_count,
        shape_mismatch_count=shape_mismatch_count,
        unresolved_identity_count=unresolved_identity_count,
        low_confidence_count=low_confidence_count,
        partial_count=partial_count,
    )


# ── 对账 ─────────────────────────────────────────────────────────────────────


def _buff_multiplier(quality: Quality, buff: FieldBuff | None) -> int:
    if buff is FieldBuff.GOLD_DOUBLE and quality is Quality.GOLD:
        return 2
    if buff is FieldBuff.PURPLE_DOUBLE and quality is Quality.PURPLE:
        return 2
    return 1


def _buff_note(buff: FieldBuff | None, buffed_items: int) -> str:
    if buff is None:
        return "buff=None（未提供/未知，不应用倍率）"
    if buff is FieldBuff.GOLD_DOUBLE:
        return f"buff=GOLD_DOUBLE（{buff.value}，金色金额/最低价 ×2，本次倍率生效 {buffed_items} 件）"
    if buff is FieldBuff.PURPLE_DOUBLE:
        return f"buff=PURPLE_DOUBLE（{buff.value}，紫色金额/最低价 ×2，本次倍率生效 {buffed_items} 件）"
    return f"buff={buff.name}（{buff.value}，无金额倍率，倍率生效 {buffed_items} 件）"


def _value_single_item(
    item: GridItem,
    bridge: LegacyCatalogBridge,
    buff: FieldBuff | None,
) -> _ItemValuation:
    """按 README §4.3 的口径计算单件藏品的最低价值。"""
    catalog_item: CatalogItem | None = (
        bridge.item_for_id(item.item_id) if item.item_id != UNKNOWN_ITEM_ID else None
    )
    multiplier: int
    if catalog_item is not None:
        multiplier = _buff_multiplier(catalog_item.quality, buff)
        return _ItemValuation(
            countable=True,
            value=catalog_item.value * multiplier,
            known=True,
            buffed=multiplier > 1,
        )
    if item.value != UNKNOWN_VALUE:
        multiplier = _buff_multiplier(item.quality, buff)
        return _ItemValuation(
            countable=True,
            value=item.value * multiplier,
            known=True,
            buffed=multiplier > 1,
        )
    if item.shape is not None:
        if item.quality is not Quality.UNKNOWN:
            quality_result: MinValueResult = bridge.min_value_quality_shape(item.quality, item.shape)
            if quality_result.found:
                multiplier = _buff_multiplier(item.quality, buff)
                return _ItemValuation(
                    countable=True,
                    value=quality_result.value * multiplier,
                    known=False,
                    buffed=multiplier > 1,
                )
            return _ItemValuation(
                countable=False,
                reason=(
                    f"shape(rows={item.shape.rows},cols={item.shape.cols}) 与品质 "
                    f"{item.quality.value} 无图鉴候选"
                ),
            )
        shape_result: MinValueResult = bridge.min_value_any_quality(item.shape)
        if shape_result.found:
            # 灰轮廓不知道品质，不能判断金/紫加倍；按同形状任意品质最低价原始值计。
            return _ItemValuation(countable=True, value=shape_result.value, known=False)
        return _ItemValuation(
            countable=False,
            reason=f"shape(rows={item.shape.rows},cols={item.shape.cols}) 无图鉴候选",
        )
    if item.quality is not Quality.UNKNOWN:
        quality_only_result: MinValueResult = bridge.min_value_quality(item.quality)
        if quality_only_result.found:
            multiplier = _buff_multiplier(item.quality, buff)
            return _ItemValuation(
                countable=True,
                value=quality_only_result.value * multiplier,
                known=False,
                buffed=multiplier > 1,
            )
        return _ItemValuation(countable=False, reason=f"品质 {item.quality.value} 无图鉴候选")
    if item.item_type is not ItemType.UNKNOWN:
        return _ItemValuation(
            countable=False,
            reason=f"仅知类型 {item.item_type.value}，不足以计算图鉴最低价",
        )
    return _ItemValuation(countable=False, reason="没有任何足以估算最低价的已知信息")


def reconcile_grid(
    items: Sequence[GridItem],
    system_estimate: int,
    buff: FieldBuff | None = None,
    *,
    bridge: LegacyCatalogBridge | None = None,
    grid_complete: bool = True,
    incomplete_detail: str = "",
) -> GridReconciliation:
    """按 README §4.3 计算最低价下界并与当前估价对账（纯函数，可独立单测）。

    - ``grid_complete=False``（覆盖/结构不完整）→ 始终 ``INCOMPLETE``；
    - ``system_estimate == 0`` → ``NO_ESTIMATE``（不强行对账，verified 也不为 True）；
    - 有藏品无法算最低价 → ``INCOMPLETE``（lower_bound 仅为可计价部分）；
    - 否则与 ``lower_bound`` 完全相等 → ``EXACT``，不等 → ``MISMATCH``。
    """
    _validate_system_estimate(system_estimate)
    _validate_buff(buff)
    if not isinstance(grid_complete, bool):
        raise GridCaptureError(f"grid_complete 必须是 bool：{grid_complete!r}")
    if not isinstance(incomplete_detail, str):
        raise GridCaptureError("incomplete_detail 必须是 str")
    effective_bridge: LegacyCatalogBridge = _validate_bridge(bridge)

    known_value: int = 0
    unknown_value: int = 0
    counted_items: int = 0
    known_items: int = 0
    estimated_items: int = 0
    buffed_items: int = 0
    uncounted_reasons: list[str] = []

    for item in items:
        if not isinstance(item, GridItem):
            raise GridCaptureError(f"reconcile_grid 只接受 GridItem：{item!r}")
        valuation: _ItemValuation = _value_single_item(item, effective_bridge, buff)
        if not valuation.countable:
            uncounted_reasons.append(f"{_item_position_label(item)}：{valuation.reason}")
            continue
        counted_items += 1
        if valuation.known:
            known_value += valuation.value
            known_items += 1
        else:
            unknown_value += valuation.value
            estimated_items += 1
        if valuation.buffed:
            buffed_items += 1

    lower_bound: int = known_value + unknown_value
    uncounted_items: int = len(uncounted_reasons)
    delta: int = system_estimate - lower_bound
    buff_note: str = _buff_note(buff, buffed_items)
    counts_note: str = (
        f"lower_bound={lower_bound}（known={known_value}/{known_items} 件，"
        f"unknown={unknown_value}/{estimated_items} 件按最低价估算，"
        f"计入 {counted_items} 件"
    )
    if uncounted_items > 0:
        counts_note += f"，另有 {uncounted_items} 件无法计价"
    counts_note += "）"

    status: GridReconciliationStatus
    detail: str
    if not grid_complete:
        status = GridReconciliationStatus.INCOMPLETE
        reason_text: str = incomplete_detail.strip() if incomplete_detail.strip() else "覆盖/结构不完整"
        detail = (
            f"对账状态 INCOMPLETE：网格覆盖/结构不完整，不进行可信对账；"
            f"{counts_note}，system_estimate={system_estimate}，delta={delta}（仅供参考）；"
            f"原因：{reason_text}；{buff_note}。"
        )
    elif system_estimate == UNKNOWN_SYSTEM_ESTIMATE:
        status = GridReconciliationStatus.NO_ESTIMATE
        detail = (
            f"未读取当前估价（system_estimate=0），未进行对账；{counts_note}；"
            f"{buff_note}。"
        )
        if uncounted_items > 0:
            detail += f"另有 {uncounted_items} 件无法计价，lower_bound 不完整。"
    elif uncounted_items > 0:
        status = GridReconciliationStatus.INCOMPLETE
        examples: str = "；".join(uncounted_reasons[:3])
        detail = (
            f"对账状态 INCOMPLETE：有 {uncounted_items} 件藏品无法估算最低价，"
            f"{counts_note} 仅为可计价部分的下界，不与 system_estimate={system_estimate} "
            f"做可信比较；无法计价示例：{examples}；{buff_note}。"
        )
    elif system_estimate == lower_bound:
        status = GridReconciliationStatus.EXACT
        detail = (
            f"对账一致：system_estimate={system_estimate}，lower_bound={lower_bound}，delta=0；"
            f"{counts_note}；{buff_note}。"
        )
    else:
        status = GridReconciliationStatus.MISMATCH
        if delta < 0:
            hint: str = (
                "当前估价低于最低价下界：可能有低置信度身份匹配（尤其结算画面被勾选/遮罩覆盖的 1×1 格）"
                "被按图鉴值高估，或把展示格误当完整 1×1 藏品；未用估价反推或篡改任何身份"
            )
        else:
            hint = "当前估价高于最低价下界：可能仍有未揭示/无法确定身份的藏品，或图鉴最低价口径与游戏估价存在差异"
        detail = (
            f"对账不一致：system_estimate={system_estimate}，lower_bound={lower_bound}，"
            f"delta={delta}（delta=system_estimate-lower_bound，超出下界 {abs(delta)}）；"
            f"{counts_note}；{hint}；{buff_note}。"
        )

    return GridReconciliation(
        status=status,
        system_estimate=system_estimate,
        lower_bound=lower_bound,
        delta=delta,
        detail=detail,
        known_value=known_value,
        unknown_value=unknown_value,
        counted_items=counted_items,
        uncounted_items=uncounted_items,
        uncounted_reasons=tuple(uncounted_reasons),
        known_items=known_items,
        estimated_items=estimated_items,
        buffed_items=buffed_items,
        buff=buff,
    )


# ── 对齐 / 拼图 / 识别 ────────────────────────────────────────────────────────


def _grid_view_gray(page: Image.Image, layout: GridGeometry) -> NDArray[np.float32]:
    gray: NDArray[np.float32] = np.asarray(page.convert("L"), dtype=np.float32)
    x0: int = int(round(layout.origin_x))
    x1: int = int(round(layout.origin_x + layout.cols * layout.cell_size))
    y0: int = int(round(layout.origin_y))
    y1: int = int(round(layout.origin_y + layout.view_rows * layout.cell_size))
    return gray[y0:y1, x0:x1]


def _trimmed_mean_abs_diff(
    first: NDArray[np.float32],
    second: NDArray[np.float32],
    margin: int,
    min_span: int,
) -> float:
    length: int = int(first.shape[0])
    diff: NDArray[np.float32]
    if length >= 2 * margin + min_span:
        diff = np.abs(first[margin:length - margin] - second[margin:length - margin])
    else:
        diff = np.abs(first - second)
    return float(diff.mean())


def _align_middle_page(
    top_view: NDArray[np.float32],
    middle_view: NDArray[np.float32],
    bottom_view: NDArray[np.float32],
    layout: GridGeometry,
) -> _MiddleAlignment:
    """在 [5 行, 10 行] 整像素偏移里，用与上/下页全部重叠区的加权平均灰度差选最优。

    每个候选的上下重叠合计约 5 行（重叠总像素恒定），按重叠高度加权，因此
    “顶页只留 1 行 + 底页 4 行”的错误候选会被那一行的高差惩罚，不会因为总差
    看起来接近而胜出（对局2 中页 512px 假峰即如此被 289px 真峰击败）。
    """
    height: int = int(top_view.shape[0])
    cell_size: float = layout.cell_size
    margin: int = int(round(cell_size * EDGE_MARGIN_RATIO))
    min_span: int = int(round(cell_size * MIN_OVERLAP_SPAN_RATIO))
    low_rows: int = max(1, layout.rows - 2 * layout.view_rows)  # 25-20=5
    high_rows: int = layout.view_rows                            # 10
    low_px: int = int(round(low_rows * cell_size))
    high_px: int = int(round(high_rows * cell_size))
    bottom_int: int = int(round(layout.bottom_offset_px))

    best_offset: int = -1
    best_score: float = float("inf")
    best_pieces: int = 0
    best_weight: int = 0
    for offset in range(low_px, high_px + 1):
        top_overlap: int = height - offset
        bottom_overlap: int = offset + height - bottom_int
        if top_overlap <= 0 and bottom_overlap <= 0:
            continue
        weighted_sum: float = 0.0
        weight_total: int = 0
        pieces: int = 0
        if top_overlap > 0:
            top_diff: float = _trimmed_mean_abs_diff(
                top_view[offset:height],
                middle_view[0:top_overlap],
                margin,
                min_span,
            )
            weighted_sum += top_diff * top_overlap
            weight_total += top_overlap
            pieces += 1
        if bottom_overlap > 0:
            bottom_diff: float = _trimmed_mean_abs_diff(
                middle_view[height - bottom_overlap:height],
                bottom_view[0:bottom_overlap],
                margin,
                min_span,
            )
            weighted_sum += bottom_diff * bottom_overlap
            weight_total += bottom_overlap
            pieces += 1
        if weight_total <= 0:
            continue
        score: float = weighted_sum / weight_total
        if score < best_score - 1e-12:
            best_offset = offset
            best_score = score
            best_pieces = pieces
            best_weight = weight_total

    if best_offset < 0:
        return _MiddleAlignment(
            valid=False,
            offset_px=0.0,
            mean_abs_diff=0.0,
            pieces=0,
            total_weight=0,
            issues=("中间页对齐失败：候选偏移范围内没有任何可用重叠区",),
        )
    min_weight: int = int(round(layout.view_height_px * 0.25))
    if best_weight < min_weight:
        return _MiddleAlignment(
            valid=False,
            offset_px=0.0,
            mean_abs_diff=best_score,
            pieces=best_pieces,
            total_weight=best_weight,
            issues=(
                f"中间页对齐失败：最佳候选 offset={best_offset}px 的有效重叠仅 {best_weight}px，"
                f"低于所需 {min_weight}px",
            ),
        )
    if best_score > ALIGNMENT_MAX_MEAN_ABS_DIFF:
        return _MiddleAlignment(
            valid=False,
            offset_px=0.0,
            mean_abs_diff=best_score,
            pieces=best_pieces,
            total_weight=best_weight,
            issues=(
                f"中间页对齐失败：最佳候选 offset={best_offset}px 的平均灰度差 "
                f"{best_score:.3f} > 阈值 {ALIGNMENT_MAX_MEAN_ABS_DIFF:.2f}；"
                "中间页可能未滚动/重复、偏移越界或不是同一回合的仓库页",
            ),
        )
    return _MiddleAlignment(
        valid=True,
        offset_px=float(best_offset),
        mean_abs_diff=best_score,
        pieces=best_pieces,
        total_weight=best_weight,
        issues=(),
    )


def _duplicate_pairs(
    views: Sequence[NDArray[np.float32]],
) -> tuple[tuple[int, int, float], ...]:
    pairs: list[tuple[int, int, float]] = []
    for left in range(len(views)):
        for right in range(left + 1, len(views)):
            diff: float = float(np.abs(views[left] - views[right]).mean())
            if diff <= DUPLICATE_PAGE_MAX_MEAN_ABS_DIFF:
                pairs.append((left, right, diff))
    return tuple(pairs)


def _choose_page_for_row(
    row: int,
    offsets_px: Sequence[float],
    valid_pages: Sequence[bool],
    layout: GridGeometry,
) -> int:
    """选「完整包含该行且距视口上下边最远」的页；无机可用返回 -1。"""
    best_index: int = -1
    best_margin: float = -float("inf")
    for index in range(len(offsets_px)):
        if not valid_pages[index]:
            continue
        offset: float = float(offsets_px[index])
        top_margin: float = row * layout.cell_size - offset
        bottom_margin: float = offset + layout.view_height_px - (row + 1) * layout.cell_size
        margin: float = min(top_margin, bottom_margin)
        if margin >= -COVERAGE_TOLERANCE_PX and margin > best_margin:
            best_margin = margin
            best_index = index
    return best_index


def _build_grid_canvas(
    pages: Sequence[Image.Image],
    offsets_px: Sequence[float],
    valid_pages: Sequence[bool],
    layout: GridGeometry,
) -> tuple[Image.Image, tuple[tuple[int, ...], ...]]:
    """只按对齐偏移重建 25 行网格列区域（其余留黑），返回画布与每页取样的行。"""
    page_arrays: list[NDArray[np.float32]] = [
        np.asarray(page.convert("RGB"), dtype=np.float32) for page in pages
    ]
    width: int = pages[0].width
    page_height: int = pages[0].height
    canvas_height: int = layout.canvas_height_px
    canvas: NDArray[np.float32] = np.zeros((canvas_height, width, 3), dtype=np.float32)
    x0: int = max(0, int(math.floor(layout.origin_x)) - CANVAS_X_PAD_PX)
    x1: int = min(
        width,
        int(math.ceil(layout.origin_x + layout.cols * layout.cell_size)) + CANVAS_X_PAD_PX,
    )
    page_rows: list[list[int]] = [[], [], []]

    for row in range(layout.rows):
        chosen: int = _choose_page_for_row(row, offsets_px, valid_pages, layout)
        if chosen < 0:
            continue
        page_rows[chosen].append(row)
        offset: float = float(offsets_px[chosen])
        y0: int = int(round(layout.origin_y + row * layout.cell_size))
        y1: int = int(round(layout.origin_y + (row + 1) * layout.cell_size))
        y0 = max(0, min(y0, canvas_height))
        y1 = max(0, min(y1, canvas_height))
        if y1 <= y0:
            continue
        # canvas 像素 cy 对应页面像素 cy - offset（页面网格顶端 oy 已包含在 cy 内）。
        source_ys: NDArray[np.float64] = np.arange(y0, y1, dtype=np.float64) - offset
        lower_y: NDArray[np.int64] = np.floor(source_ys).astype(np.int64)
        frac: NDArray[np.float32] = (source_ys - lower_y).astype(np.float32)[:, None, None]
        lower_y = np.clip(lower_y, 0, page_height - 2)
        upper_y: NDArray[np.int64] = lower_y + 1
        block: NDArray[np.float32] = (
            page_arrays[chosen][lower_y, x0:x1] * (1.0 - frac)
            + page_arrays[chosen][upper_y, x0:x1] * frac
        )
        canvas[y0:y1, x0:x1] = block

    canvas_uint8: NDArray[np.uint8] = np.clip(np.rint(canvas), 0, 255).astype(np.uint8)
    canvas_image: Image.Image = Image.fromarray(canvas_uint8)
    page_row_tuple: tuple[tuple[int, ...], ...] = tuple(tuple(rows) for rows in page_rows)
    return (canvas_image, page_row_tuple)


def _run_vendor_recognizer(
    image: Image.Image,
    database: ItemDatabase,
    layout: GridGeometry,
    rows: int,
) -> tuple[RecognizedItem, ...]:
    from nte_auction.perception.vendor import grid_recognizer as vendor

    results, _scroll_rows = vendor.recognize_frame(
        image,
        database,
        grid=(layout.origin_x, layout.origin_y, layout.cell_size),
        row_offset=0,
        check_phase=False,
        refine=False,
        rows=rows,
    )
    if not isinstance(results, list):
        raise GridCaptureError(f"vendor.recognize_frame 返回了非法结果：{type(results).__name__}")
    return tuple(results)


def _recognized_block_from_vendor(raw: RecognizedItem) -> RecognizedBlock:
    """第三方 ``RecognizedItem`` → 已校验的 ``RecognizedBlock``（弱类型入口校验）。"""
    raw_color: str | None = raw.color
    raw_name: str | None = raw.item_name
    raw_score: float = raw.score
    raw_cut: str = raw.cut
    if raw.color is not None and not isinstance(raw_color, str):
        raise GridCaptureError(f"vendor 识别项 color 非法：{raw_color!r}")
    if raw.item_name is not None and not isinstance(raw_name, str):
        raise GridCaptureError(f"vendor 识别项 item_name 非法：{raw_name!r}")
    if isinstance(raw_score, bool) or not isinstance(raw_score, (int, float)):
        raise GridCaptureError(f"vendor 识别项 score 非法：{raw_score!r}")
    if not isinstance(raw_cut, str):
        raise GridCaptureError(f"vendor 识别项 cut 非法：{raw_cut!r}")
    for label, value in (
        ("truncated", raw.truncated),
        ("partial", raw.partial),
        ("no_shape", raw.no_shape),
    ):
        if not isinstance(value, bool):
            raise GridCaptureError(f"vendor 识别项 {label} 非法：{value!r}")
    return RecognizedBlock(
        x=raw.x,
        y=raw.y,
        w=raw.w,
        h=raw.h,
        color=raw_color,
        item_name=raw_name,
        score=float(raw_score),
        truncated=raw.truncated,
        partial=raw.partial,
        no_shape=raw.no_shape,
        cut=raw_cut,
    )


def _blocks_from_vendor(raw_items: Sequence[RecognizedItem]) -> tuple[RecognizedBlock, ...]:
    blocks: list[RecognizedBlock] = []
    for raw in raw_items:
        blocks.append(_recognized_block_from_vendor(raw))
    return tuple(blocks)


def _observation(
    index: int,
    layout: GridGeometry,
    offset_px: float,
    valid: bool,
    fully_visible_rows: tuple[int, ...],
    sampled_rows: tuple[int, ...],
    frame_ids: tuple[int, ...],
    has_frame_id: bool,
    alignment_diff: float,
    alignment_pieces: int,
    issues: tuple[str, ...],
) -> GridPageObservation:
    frame_id: int = frame_ids[index] if has_frame_id else 0
    effective_offset: float = offset_px if valid else 0.0
    return GridPageObservation(
        page_index=index,
        role=_PAGE_ROLES[index],
        abs_offset_px=effective_offset,
        abs_start_row=effective_offset / layout.cell_size,
        fully_visible_rows=fully_visible_rows,
        frame_id=frame_id,
        has_frame_id=has_frame_id,
        valid=valid,
        alignment_diff=alignment_diff,
        alignment_pieces=alignment_pieces,
        sampled_rows=sampled_rows,
        issues=issues,
    )


# ── 主入口 ───────────────────────────────────────────────────────────────────


def merge_grid_pages(
    pages: Sequence[Image.Image],
    *,
    system_estimate: int,
    buff: FieldBuff | None,
    layout: GridGeometry = DEFAULT_GRID,
    frame_ids: Sequence[int] = (),
    round_no: int = 0,
    bridge: LegacyCatalogBridge | None = None,
) -> GridCaptureResult:
    """三页（顶/中/底）→ 对齐、整仓重建、识别转换、覆盖检查与当前估价对账。

    输入画像必须是已归一化 1920×1080 RGB（``crop/resize`` 由调用方负责）；
    不点击、不滚动、不 OCR。校验失败抛 ``GridCaptureError``（带清晰原因）。
    输入合法但中间页无效/重复/对齐失败时返回 ``complete=False`` 的结果，
    ``issues`` 会列出缺失的具体行，不会把不完整网格当完整。

    ``frame_ids`` 长度须为 0 或 3，分别对应三页；缺省时页面观测的
    ``has_frame_id=False``。``round_no`` 允许 0..6（0=未提供）。
    """
    validated_pages: tuple[Image.Image, ...] = _validate_pages(pages)
    _validate_layout(layout)
    _validate_system_estimate(system_estimate)
    _validate_buff(buff)
    _validate_round_no(round_no)
    frame_id_values: tuple[int, ...] = _validate_frame_ids(frame_ids)
    effective_bridge: LegacyCatalogBridge = _validate_bridge(bridge)

    views: tuple[NDArray[np.float32], ...] = tuple(
        _grid_view_gray(page, layout) for page in validated_pages
    )
    duplicates: tuple[tuple[int, int, float], ...] = _duplicate_pairs(views)
    top_mid_duplicate: bool = any(left == 0 and right == 1 for left, right, _ in duplicates)
    middle_bottom_duplicate: bool = any(left == 1 and right == 2 for left, right, _ in duplicates)
    top_bottom_duplicate: bool = any(left == 0 and right == 2 for left, right, _ in duplicates)

    page_issue_lists: list[list[str]] = [[], [], []]
    top_valid: bool = True
    middle_valid: bool = True
    bottom_valid: bool = True
    middle_offset: float = 0.0
    alignment_diff: float = 0.0
    alignment_pieces: int = 0

    if top_bottom_duplicate:
        top_valid = False
        middle_valid = False
        bottom_valid = False
        anchor_message: str = (
            "顶页与底页几乎相同（重复采集/未滚动），无法作为整仓上下锚点，整次采集判为无效"
        )
        page_issue_lists[0].append(anchor_message)
        page_issue_lists[1].append("顶/底锚点冲突，中间页偏移不可信，已判无效")
        page_issue_lists[2].append(anchor_message)
    elif top_mid_duplicate or middle_bottom_duplicate:
        middle_valid = False
        duplicate_target: str = "顶页" if top_mid_duplicate else "底页"
        page_issue_lists[1].append(
            f"中间页与{duplicate_target}几乎相同（重复采集/未滚动），中间页无效；"
            "不会把重复页当作可见的 10..14 行"
        )
    else:
        alignment: _MiddleAlignment = _align_middle_page(views[0], views[1], views[2], layout)
        alignment_diff = alignment.mean_abs_diff
        alignment_pieces = alignment.pieces
        if alignment.valid:
            middle_offset = alignment.offset_px
        else:
            middle_valid = False
            page_issue_lists[1].extend(alignment.issues)

    valid_flags: tuple[bool, bool, bool] = (top_valid, middle_valid, bottom_valid)
    offsets: tuple[float, float, float] = (
        0.0,
        middle_offset if middle_valid else 0.0,
        layout.bottom_offset_px if bottom_valid else 0.0,
    )
    coverage: GridCoverage = evaluate_grid_coverage(offsets, layout, valid_flags)
    coverage_issues: list[str] = []
    if coverage.missing_rows:
        coverage_issues.append(
            f"覆盖不完整：缺少完整可见行 {_format_rows(coverage.missing_rows)}"
            f"（共 {len(coverage.missing_rows)} 行）；未把不完整网格当完整，complete=False"
        )

    canvas: Image.Image
    sampled_rows: tuple[tuple[int, ...], ...]
    canvas, sampled_rows = _build_grid_canvas(validated_pages, offsets, valid_flags, layout)

    database: ItemDatabase = _cached_vendor_database()
    vendor_items: tuple[RecognizedItem, ...] = _run_vendor_recognizer(
        canvas, database, layout, layout.rows
    )
    blocks: tuple[RecognizedBlock, ...] = _blocks_from_vendor(vendor_items)
    conversion: GridItemConversion = grid_items_from_recognized(
        blocks, effective_bridge, layout
    )

    page_issues: list[str] = (
        list(page_issue_lists[0]) + list(page_issue_lists[1]) + list(page_issue_lists[2])
    )
    structural_notes: list[str] = []
    structural_notes.extend(page_issues)
    structural_notes.extend(coverage_issues)
    structural_notes.extend(conversion.issues)
    structural_complete: bool = (
        top_valid
        and middle_valid
        and bottom_valid
        and coverage.complete
        and conversion.complete
    )
    incomplete_detail: str = "；".join(structural_notes)

    reconciliation: GridReconciliation = reconcile_grid(
        conversion.items,
        system_estimate,
        buff,
        bridge=effective_bridge,
        grid_complete=structural_complete,
        incomplete_detail=incomplete_detail,
    )
    verified: bool = (
        structural_complete
        and reconciliation.status is GridReconciliationStatus.EXACT
        # 结构/对账只是必要条件：低置信身份、partial 局部匹配或图鉴 shape
        # 冲突都会进入 conversion.issues，此时即使总和对上也不得自动放行。
        and not conversion.issues
    )

    issues: list[str] = []
    issues.extend(page_issues)
    issues.extend(coverage_issues)
    issues.extend(conversion.issues)
    if reconciliation.status is GridReconciliationStatus.MISMATCH:
        issues.append(
            f"对账不一致：system_estimate={system_estimate}，"
            f"lower_bound={reconciliation.lower_bound}，delta={reconciliation.delta}"
            "（详见 reconciliation.detail）"
        )
    elif reconciliation.status is GridReconciliationStatus.NO_ESTIMATE:
        issues.append("未读取当前估价（system_estimate=0），未对账，verified=False")
    elif (
        reconciliation.status is GridReconciliationStatus.INCOMPLETE
        and structural_complete
    ):
        issues.append(
            f"对账无法完成：有 {reconciliation.uncounted_items} 件藏品无法估算最低价"
            "（详见 reconciliation.detail）"
        )

    observations: tuple[GridPageObservation, ...] = tuple(
        _observation(
            index=index,
            layout=layout,
            offset_px=offsets[index],
            valid=valid_flags[index],
            fully_visible_rows=coverage.per_page_rows[index],
            sampled_rows=sampled_rows[index],
            frame_ids=frame_id_values,
            has_frame_id=len(frame_id_values) == EXPECTED_PAGE_COUNT,
            alignment_diff=alignment_diff if index == 1 else 0.0,
            alignment_pieces=alignment_pieces if index == 1 else 0,
            issues=tuple(page_issue_lists[index]),
        )
        for index in range(EXPECTED_PAGE_COUNT)
    )

    return GridCaptureResult(
        items=conversion.items,
        pages=observations,
        complete=structural_complete,
        verified=verified,
        reconciliation=reconciliation,
        issues=tuple(issues),
        round_no=round_no,
        system_estimate=system_estimate,
        buff=buff,
        layout=layout,
        canvas=canvas,
    )


def recognize_single_grid_page(
    page: Image.Image,
    *,
    system_estimate: int = 0,
    buff: FieldBuff | None = None,
    layout: GridGeometry = DEFAULT_GRID,
    frame_id: int = 0,
    round_no: int = 0,
    bridge: LegacyCatalogBridge | None = None,
) -> GridCaptureResult:
    """单页诊断（明确非完整）：只识别当前可见行，``complete`` 恒为 False。

    仅用于调试/截屏诊断，不能当作整仓输入放行。缺失行会写入 issues 与
    ``reconciliation.status=INCOMPLETE``。
    """
    validated_page: Image.Image = _validate_single_page(page)
    _validate_layout(layout)
    _validate_system_estimate(system_estimate)
    _validate_buff(buff)
    _validate_round_no(round_no)
    if not isinstance(frame_id, int) or isinstance(frame_id, bool):
        raise GridCaptureError(f"frame_id 必须是 int：{frame_id!r}")
    effective_bridge: LegacyCatalogBridge = _validate_bridge(bridge)

    offsets: tuple[float, ...] = (0.0,)
    coverage: GridCoverage = evaluate_grid_coverage(offsets, layout, (True,))
    coverage_issues: list[str] = [
        "单页诊断：仅识别当前页可视行，不是完整整仓，complete=False"
    ]
    if coverage.missing_rows:
        coverage_issues.append(
            f"覆盖不完整：缺少完整可见行 {_format_rows(coverage.missing_rows)}"
            f"（共 {len(coverage.missing_rows)} 行）"
        )

    database: ItemDatabase = _cached_vendor_database()
    vendor_items: tuple[RecognizedItem, ...] = _run_vendor_recognizer(
        validated_page, database, layout, layout.view_rows
    )
    blocks: tuple[RecognizedBlock, ...] = _blocks_from_vendor(vendor_items)
    conversion: GridItemConversion = grid_items_from_recognized(
        blocks, effective_bridge, layout
    )

    structural_notes: list[str] = list(coverage_issues)
    structural_notes.extend(conversion.issues)
    reconciliation: GridReconciliation = reconcile_grid(
        conversion.items,
        system_estimate,
        buff,
        bridge=effective_bridge,
        grid_complete=False,
        incomplete_detail="；".join(structural_notes),
    )
    observation: GridPageObservation = _observation(
        index=0,
        layout=layout,
        offset_px=0.0,
        valid=True,
        fully_visible_rows=coverage.per_page_rows[0],
        sampled_rows=coverage.per_page_rows[0],
        frame_ids=(frame_id,),
        has_frame_id=True,
        alignment_diff=0.0,
        alignment_pieces=0,
        issues=(),
    )
    issues: list[str] = []
    issues.extend(coverage_issues)
    issues.extend(conversion.issues)
    if reconciliation.status is GridReconciliationStatus.NO_ESTIMATE:
        issues.append("未读取当前估价（system_estimate=0），未对账，verified=False")
    return GridCaptureResult(
        items=conversion.items,
        pages=(observation,),
        complete=False,
        verified=False,
        reconciliation=reconciliation,
        issues=tuple(issues),
        round_no=round_no,
        system_estimate=system_estimate,
        buff=buff,
        layout=layout,
        canvas=validated_page,
    )
