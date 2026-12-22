"""固定 1920×1080 网格：三页固定切片直拼、模板识别与当前估价对账。

输入约定（本模块只处理图像，不负责截图/滚动/点击/OCR）：
- 恰好 3 张 1920×1080 RGB 页面，顺序固定为「滚到顶 / 中 / 底」；
- 顶页取 R1–R8、中页取 R9–R18、底页取 R19–R25，三片无重叠直拼成
  566×1409，再贴回 1920×1622 画布调用 ``vendor.grid_recognizer``；
- 不搜索中页偏移、不做重复页/空页/覆盖率推断：三页由固定滚动点击产生，
  小仓/空仓的中页与底页可以几乎相同甚至全空，仍按固定切片信任它们。

结果语义：
- ``complete``：识别转换结构完整（无页边缘截断、越界、轮廓重叠等）；
- ``reconciliation.status``：图鉴最低价下界与 ``system_estimate`` 的对账状态；
- ``verified``：仅当 ``complete=True``、``status == EXACT`` 且没有任何
  ``conversion.issues``（低置信/partial/shape 冲突等）时为 True。

对账下界（沿用 perception/README §4.3）：
- 已知身份：图鉴 ``value``；``GOLD_DOUBLE`` 时金色 ×2，``PURPLE_DOUBLE`` 时紫色 ×2；
- 只有形状+品质：同品质同形状最低价（再按品质应用倍率）；
- 只有形状（灰轮廓）：同形状任意品质最低价（品质未知，不应用倍率）；
- 只有品质（display 展示格，画面占位 1×1）：同品质 **1×1** 藏品最低价
  原值，**不叠场地倍率**；不是该品质所有形状的最低价。实测红色彩格按
  50,000/格计，而红色全形状最低价是 29,977；2026-12-21 加倍局实测紫色彩格
  按 1,988 原值计入（×2 会多算 delta=1,988）；
- 无可算值：跳过并记录，令对账状态为 ``INCOMPLETE``（不精确对账）。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum
from functools import lru_cache
from typing import TYPE_CHECKING

from PIL import Image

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

# ── 1920×1080 固定网格标定（与 agent/layout.py 的 1080p 点击坐标配套） ─────
GRID_ORIGIN_X: float = 1313.86
GRID_ORIGIN_Y: float = 212.25
GRID_CELL_SIZE: float = 56.29

EXPECTED_PAGE_COUNT: int = 3
PAGE_WIDTH: int = 1920
PAGE_HEIGHT: int = 1080
PAGE_MODE: str = "RGB"

# 固定滚动点击后三页的取图框（1920×1080 原图坐标，左闭右开）。
# 顶 R1–R8（566×453，含 R8 上方 2px 行边界）、中 R9–R18（566×562）、
# 底 R19–R25（566×394），无重叠直拼 566×1409（右边框 +2px）。
# 2026-12-21 R1 实测按用户逐像素比对修正：顶页下边界 663→665（+2px）；
# 中页下边界 776→774（收缩 2px，避开视窗底边暗行 y=775 及下方边线）；
# 底页下边界 776→775（收缩 1px）。中页若带 y=775 的暗边，会把跨 row17/18
# 的 4×4、2×3 藏品分别切成两件 2×4、1×3。
GRID_SLICE_BOXES: tuple[tuple[int, int, int, int], ...] = (
    (1313, 212, 1879, 665),
    (1313, 212, 1879, 774),
    (1313, 381, 1879, 775),
)
GRID_SLICE_ROW_RANGES: tuple[tuple[int, int], ...] = (
    (0, 8),
    (8, 18),
    (18, 25),
)
# 10 行可视网格（抓图稳定比较 / debug 单页）；25 行整仓裁切框与画布尺寸。
GRID_VIEW_BOX: tuple[int, int, int, int] = (1313, 212, 1879, 776)
GRID_STITCHED_BOX: tuple[int, int, int, int] = (1313, 212, 1879, 1621)
GRID_CANVAS_SIZE: tuple[int, int] = (1920, 1622)

LOW_CONFIDENCE_IDENTITY_SCORE: float = 0.65  # 低于此分的已匹配身份只记 issue，不静默丢弃
_DISPLAY_CELL_SHAPE: GridShape = GridShape(rows=1, cols=1)


# ── 错误、枚举与数据模型 ──────────────────────────────────────────────────────


class GridCaptureError(ValueError):
    """网格采集输入/结构错误（可被调用方捕获后转成结果型失败）。"""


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


@dataclass(frozen=True, slots=True)
class GridPageObservation:
    """单页采样记录：角色、来源帧与固定切片对应的行。"""

    page_index: int
    role: GridPageRole
    sampled_rows: tuple[int, ...]
    frame_id: int = 0
    has_frame_id: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.page_index, int) or isinstance(self.page_index, bool):
            raise GridCaptureError(f"GridPageObservation.page_index 必须是 int：{self.page_index!r}")
        if not isinstance(self.role, GridPageRole):
            raise GridCaptureError(f"GridPageObservation.role 非法：{self.role!r}")
        if not isinstance(self.sampled_rows, tuple):
            raise GridCaptureError("GridPageObservation.sampled_rows 必须是 tuple")
        for row in self.sampled_rows:
            if not isinstance(row, int) or isinstance(row, bool) or not 0 <= row < GRID_ROWS:
                raise GridCaptureError(f"GridPageObservation.sampled_rows 含非法行号：{row!r}")
        if list(self.sampled_rows) != sorted(set(self.sampled_rows)):
            raise GridCaptureError("GridPageObservation.sampled_rows 必须升序且不重复")
        if not isinstance(self.frame_id, int) or isinstance(self.frame_id, bool):
            raise GridCaptureError("GridPageObservation.frame_id 必须是 int")
        if not isinstance(self.has_frame_id, bool):
            raise GridCaptureError("GridPageObservation.has_frame_id 必须是 bool")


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

    - ``complete``：识别转换结构完整（无截断/越界/轮廓重叠）；
      不等于识别全对（低置信度匹配仍可能出现在完整结果里并记 issue）；
    - ``verified``：仅 ``complete=True``、``reconciliation.status is EXACT`` 且
      ``conversion.issues`` 为空时为 True（低置信/partial/shape 冲突不放行）。
      NO_ESTIMATE / MISMATCH / INCOMPLETE 一律不 verified，适配器默认不得放行；
    - ``conversion_issues``：转换阶段的问题（与对账 issue 分开保留，供上层
      区分“纯对账差异”和识别/结构问题；旧调用方可不读）；
    - ``canvas``：固定切片拼出的 1920×1622 识别/调试画布，不参与相等比较。
    """

    items: tuple[GridItem, ...]
    pages: tuple[GridPageObservation, ...]
    complete: bool
    verified: bool
    reconciliation: GridReconciliation
    issues: tuple[str, ...]
    conversion_issues: tuple[str, ...] = ()
    round_no: int = 0
    system_estimate: int = 0
    buff: FieldBuff | None = None
    canvas: Image.Image | None = field(default=None, compare=False, repr=False)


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
            "缺页不能拼出 25 行，不做猜测"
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
                "本程序只支持 1920×1080 游戏客户区"
            )
        validated.append(page)
    return tuple(validated)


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
            or block.x + block.w > GRID_COLS
            or block.y + block.h > GRID_ROWS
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
        return (
            f"buff=GOLD_DOUBLE（{buff.value}，金色已确认价值/已知轮廓最低价 ×2；"
            f"仅品质彩格最低价按原值计，本次倍率生效 {buffed_items} 件）"
        )
    if buff is FieldBuff.PURPLE_DOUBLE:
        return (
            f"buff=PURPLE_DOUBLE（{buff.value}，紫色已确认价值/已知轮廓最低价 ×2；"
            f"仅品质彩格最低价按原值计，本次倍率生效 {buffed_items} 件）"
        )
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
        # 1×1 品质彩格只揭示了“品质 + 一个 1×1 展示格”：游戏“当前估价”
        # 按同品质 1×1 藏品的最低价计，而不是该品质所有形状的最低价。
        # 2026-12-21 R2 实测：两个红色彩格各计 50,000（「泪滴」），旧算法按
        # 红色全形状最低 29,977（1×2「酥酥酥天丼」/1×3「最爱的披萨」）
        # 少算 2×20,023=40,046，恰好是那次对账 delta。display 仍不冒充
        # 1×1 藏品（真实轮廓未知，shape 保持 None）。
        # 同日加倍局实测：已揭盲紫件与紫色轮廓的最低/实际价值按 ×2 计，但
        # 纯品质紫色彩格只按原值 1,988 计入，不叠倍率；若误 ×2 成 3,976，
        # 下界会比 system_estimate 高 1,988（2026-12-21 第二局 R2）。
        quality_only_result: MinValueResult = bridge.min_value_quality_shape(
            item.quality, _DISPLAY_CELL_SHAPE
        )
        if quality_only_result.found:
            return _ItemValuation(
                countable=True,
                value=quality_only_result.value,
                known=False,
                buffed=False,
            )
        return _ItemValuation(
            countable=False,
            reason=f"品质 {item.quality.value} 无 1×1 图鉴候选",
        )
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

    - ``grid_complete=False``（识别转换结构不完整）→ 始终 ``INCOMPLETE``；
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
        reason_text: str = incomplete_detail.strip() if incomplete_detail.strip() else "识别转换结构不完整"
        detail = (
            f"对账状态 INCOMPLETE：识别转换结构不完整，不进行可信对账；"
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


def grid_item_debug_dict(item: GridItem) -> dict[str, object]:
    """把单件网格观测转成 debug JSON 条目。

    ``pos`` 与 ``display`` **语义互斥**：两个键始终都输出，但只有一个非 ``None``，
    另一个为 ``None``。

    - 轮廓已知：``pos={"row": r, "col": c}`` 是占位矩形左上角，
      ``display=None``，``shape=[rows, cols]``；
    - 只有 1×1 品质彩格：``pos=None``，``display={"row": r, "col": c}`` 是彩格
      所在格，``shape=None``；真实轮廓/左上角仍未知。

    两者皆为 **0 基网格坐标**（``row+1``/``col+1`` 即 1 基行/列），不是像素坐标、
    不是中心点、不是识别顺序。同一项的 ``pos`` 与 ``display`` 不会同时非空。
    """
    if not isinstance(item, GridItem):
        raise GridCaptureError(f"grid_item_debug_dict 只接受 GridItem：{item!r}")
    pos_payload: dict[str, int] | None = None
    display_payload: dict[str, int] | None = None
    if item.pos is not None:
        pos_payload = {"row": item.pos.row, "col": item.pos.col}
    elif item.display is not None:
        display_payload = {"row": item.display.row, "col": item.display.col}
    else:
        raise GridCaptureError("GridItem 既无 pos 也无 display，无法序列化为 debug 条目")
    return {
        "pos": pos_payload,
        "display": display_payload,
        "shape": [item.shape.rows, item.shape.cols] if item.shape is not None else None,
        "quality": item.quality.value,
        "item_id": item.item_id,
        "value": item.value,
        "item_type": item.item_type.value,
    }


# ── 拼图 / 识别 ──────────────────────────────────────────────────────────────


def _build_fixed_canvas(pages: tuple[Image.Image, ...]) -> Image.Image:
    """顶 R1–R8 + 中 R9–R18 + 底 R19–R25 → 566×1409 → 贴近 1920×1622 画布。"""
    slices: tuple[Image.Image, ...] = tuple(
        page.crop(box) for page, box in zip(pages, GRID_SLICE_BOXES, strict=True)
    )
    width: int = GRID_STITCHED_BOX[2] - GRID_STITCHED_BOX[0]
    height: int = GRID_STITCHED_BOX[3] - GRID_STITCHED_BOX[1]
    stitched: Image.Image = Image.new("RGB", (width, height), (0, 0, 0))
    y: int = 0
    for slice_image in slices:
        stitched.paste(slice_image, (0, y))
        y += slice_image.height
    if y != height:
        raise GridCaptureError(f"固定切片总高 {y} != {height}")
    canvas: Image.Image = Image.new("RGB", GRID_CANVAS_SIZE, (0, 0, 0))
    canvas.paste(stitched, (GRID_STITCHED_BOX[0], GRID_STITCHED_BOX[1]))
    return canvas


def _page_observations(
    frame_ids: tuple[int, ...],
    has_frame_ids: bool,
) -> tuple[GridPageObservation, ...]:
    return tuple(
        GridPageObservation(
            page_index=index,
            role=_PAGE_ROLES[index],
            sampled_rows=tuple(range(start, stop)),
            frame_id=frame_ids[index] if has_frame_ids else 0,
            has_frame_id=has_frame_ids,
        )
        for index, (start, stop) in enumerate(GRID_SLICE_ROW_RANGES)
    )


def _run_vendor_recognizer(
    image: Image.Image,
    database: ItemDatabase,
    rows: int,
) -> tuple[RecognizedItem, ...]:
    from nte_auction.perception.vendor import grid_recognizer as vendor

    results, _scroll_rows = vendor.recognize_frame(
        image,
        database,
        grid=(GRID_ORIGIN_X, GRID_ORIGIN_Y, GRID_CELL_SIZE),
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
    return tuple(_recognized_block_from_vendor(raw) for raw in raw_items)


def _reconciliation_issues(
    conversion: GridItemConversion,
    reconciliation: GridReconciliation,
    *,
    system_estimate: int,
    structural_complete: bool,
) -> tuple[str, ...]:
    issues: list[str] = list(conversion.issues)
    if reconciliation.status is GridReconciliationStatus.MISMATCH:
        issues.append(
            f"对账不一致：system_estimate={system_estimate}，"
            f"lower_bound={reconciliation.lower_bound}，"
            f"delta={reconciliation.delta}（详见 reconciliation.detail）"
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
    return tuple(issues)


# ── 主入口 ───────────────────────────────────────────────────────────────────


def merge_grid_pages(
    pages: Sequence[Image.Image],
    *,
    system_estimate: int,
    buff: FieldBuff | None,
    frame_ids: Sequence[int] = (),
    round_no: int = 0,
    bridge: LegacyCatalogBridge | None = None,
) -> GridCaptureResult:
    """三张 1920×1080 顶/中/底页面 → 固定切片直拼 → 识别/转换 → 对账。

    固定取顶页 R1–R8、中页 R9–R18、底页 R19–R25，无重叠直拼 566×1409。
    不搜索偏移、不因重复/全空页面中止：小仓和空仓同样按这三片拼接识别。
    ``complete`` 只表示识别转换结构完整（无截断/越界/重叠），``verified``
    仍严格要求 ``EXACT`` 且无任何 conversion issue。
    """
    validated_pages: tuple[Image.Image, ...] = _validate_pages(pages)
    _validate_system_estimate(system_estimate)
    _validate_buff(buff)
    _validate_round_no(round_no)
    frame_id_values: tuple[int, ...] = _validate_frame_ids(frame_ids)
    effective_bridge: LegacyCatalogBridge = _validate_bridge(bridge)

    canvas: Image.Image = _build_fixed_canvas(validated_pages)
    database: ItemDatabase = _cached_vendor_database()
    vendor_items: tuple[RecognizedItem, ...] = _run_vendor_recognizer(
        canvas, database, GRID_ROWS
    )
    blocks: tuple[RecognizedBlock, ...] = _blocks_from_vendor(vendor_items)
    conversion: GridItemConversion = grid_items_from_recognized(
        blocks, effective_bridge
    )
    structural_complete: bool = bool(conversion.complete)
    reconciliation: GridReconciliation = reconcile_grid(
        conversion.items,
        system_estimate,
        buff,
        bridge=effective_bridge,
        grid_complete=structural_complete,
        incomplete_detail="；".join(conversion.issues),
    )
    verified: bool = (
        structural_complete
        and reconciliation.status is GridReconciliationStatus.EXACT
        and not conversion.issues
    )
    issues: tuple[str, ...] = _reconciliation_issues(
        conversion,
        reconciliation,
        system_estimate=system_estimate,
        structural_complete=structural_complete,
    )
    has_frame_ids: bool = len(frame_id_values) == EXPECTED_PAGE_COUNT
    return GridCaptureResult(
        items=conversion.items,
        pages=_page_observations(frame_id_values, has_frame_ids),
        complete=structural_complete,
        verified=verified,
        reconciliation=reconciliation,
        issues=issues,
        conversion_issues=tuple(conversion.issues),
        round_no=round_no,
        system_estimate=system_estimate,
        buff=buff,
        canvas=canvas,
    )
