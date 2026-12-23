# -*- coding: utf-8 -*-
"""按固定顺序给 30 个界面的 1920×1080 截图绘制判定区域与跳转动作标记。

用法（在项目根目录运行）：

    .venv\\Scripts\\python.exe scripts\\mark_page_network.py <截图目录>
    .venv\\Scripts\\python.exe scripts\\mark_page_network.py <截图目录> --single 4
    .venv\\Scripts\\python.exe scripts\\mark_page_network.py <截图目录> --only 4,10,30
    python scripts/mark_page_network.py --list-order
    python scripts/mark_page_network.py <截图目录> --apply [--single 4]
    python scripts/mark_page_network.py <截图目录> --font C:\\Windows\\Fonts\\msyh.ttc

约定：
- 截图目录下预先放置按固定顺序命名的 ``1.png`` ~ ``30.png``（均为 1920×1080）；
- 输出目录为 ``<截图目录>/mark/``，输出文件为 ``1-mark.png`` ~ ``30-mark.png``；
- 同时写出 ``mark/order.txt`` 记录 30 个文件与界面的对应顺序。

微调数据（判定区域与动作点分开存放，方便手动微调后再应用）：
- ``mark/tune/<编号>/anchors.json``：界面判定（标点）区域坐标；
- ``mark/tune/<编号>/actions.json``：点击/滚轮动作点坐标；
- 首次运行自动从正式代码 ``PAGE_GRAPH`` 导出；手工修改后重跑脚本按微调数据出图；
- ``--apply`` 校验后把坐标写回正式代码常量 ``catalog`` / ``quick_probe`` / ``layout``，
  并同步所有引用同一 ``source_ref`` 的 tune 文件；``--reset-tune`` 恢复正式代码基线。

标记含义：
- 红色实线框：局部判定条件的实际截取区域，框边与 ``OcrRegion`` 等大；
- 橙色虚线框：局部排除条件的实际截取区域；
- 绿色十字：点击动作的点击点；黄色菱形：滚轮动作的滚动点；
- 无坐标的按键/停顿/全图兜底判定/纯等待边：列在“其他判定 / 无坐标动作”说明中。

脚本除显式 ``--apply`` 外只读本地截图与微调数据并写 ``mark/``，不读游戏、不发输入。
"""

from __future__ import annotations

import ast
import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path
from typing import TypeVar

ROOT: Path = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

import nte_auction.agent.layout as layout_module  # noqa: E402
import nte_auction.navigation.catalog as catalog_module  # noqa: E402
import nte_auction.perception.quick_probe as quick_probe_module  # noqa: E402
from nte_auction.agent.layout import DesignPoint  # noqa: E402
from nte_auction.navigation import PAGE_GRAPH, PageId  # noqa: E402
from nte_auction.navigation.model import (  # noqa: E402
    ActionSpec,
    ClickAction,
    KeyAction,
    PageActionId,
    PageSpec,
    PauseAction,
    ScrollAction,
    TextMatcher,
    TransitionSpec,
)
from nte_auction.perception.ocr import OcrRegion  # noqa: E402

DESIGN_WIDTH: int = 1920
DESIGN_HEIGHT: int = 1080

TUNE_SCHEMA_VERSION: int = 1
TUNE_DIR_NAME: str = "tune"
TUNE_README_NAME: str = "README.txt"
SRC_PACKAGE_DIR: Path = ROOT / "src" / "nte_auction"
CITY_LIFE_SCROLL_NOTCHES_REF: str = "layout._CITY_LIFE_SCROLL_DOWN_NOTCHES"

MAX_LABEL_WIDTH: int = 760
MAX_HEADER_WIDTH: int = 1000
MAX_NOTES_WIDTH: int = 940

PADDING_X: int = 7
PADDING_Y: int = 5
MARGIN: int = 16

COLOR_WHITE: tuple[int, int, int] = (255, 255, 255)
COLOR_TEXT: tuple[int, int, int] = (232, 232, 232)
COLOR_MUTED: tuple[int, int, int] = (205, 214, 228)
COLOR_CONDITION: tuple[int, int, int] = (255, 64, 64)
COLOR_EXCLUSION: tuple[int, int, int] = (255, 165, 0)
COLOR_CLICK: tuple[int, int, int] = (0, 235, 120)
COLOR_SCROLL: tuple[int, int, int] = (255, 215, 0)
COLOR_NOTE_TITLE: tuple[int, int, int] = (255, 224, 130)

# 采集顺序：游戏主界面 → 拍卖主页及主页弹层 → 每回合（回合页/出价层/仪器列表）
# → 共用举报/退出确认 → 结算。
PAGE_ORDER: tuple[PageId, ...] = (
    PageId.GAME_MAIN_WORLD,
    PageId.GAME_MAIN_MAP,
    PageId.GAME_MAIN_CITY_LIFE,
    PageId.AUCTION_HOME,
    PageId.HOME_VENUE_SELECT,
    PageId.HOME_INSTRUMENT_PANEL,
    PageId.HOME_REFILL_CONFIRM,
    PageId.HOME_PURCHASE_CONFIRM,
    PageId.HOME_START_CONFIRM,
    PageId.AUCTION_ROUND_1,
    PageId.ROUND_1_BID_ENTRY,
    PageId.ROUND_1_INSTRUMENT_LIST,
    PageId.AUCTION_ROUND_2,
    PageId.ROUND_2_BID_ENTRY,
    PageId.ROUND_2_INSTRUMENT_LIST,
    PageId.AUCTION_ROUND_3,
    PageId.ROUND_3_BID_ENTRY,
    PageId.ROUND_3_INSTRUMENT_LIST,
    PageId.AUCTION_ROUND_4,
    PageId.ROUND_4_BID_ENTRY,
    PageId.ROUND_4_INSTRUMENT_LIST,
    PageId.AUCTION_ROUND_5,
    PageId.ROUND_5_BID_ENTRY,
    PageId.ROUND_5_INSTRUMENT_LIST,
    PageId.AUCTION_ROUND_6,
    PageId.ROUND_6_BID_ENTRY,
    PageId.ROUND_6_INSTRUMENT_LIST,
    PageId.REPORT,
    PageId.EXIT_CONFIRM,
    PageId.AUCTION_SETTLEMENT,
)

_FONT_CANDIDATES: tuple[Path, ...] = (
    Path("C:/Windows/Fonts/msyh.ttc"),
    Path("C:/Windows/Fonts/msyhbd.ttc"),
    Path("C:/Windows/Fonts/simhei.ttf"),
    Path("C:/Windows/Fonts/simsun.ttc"),
    Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
    Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
    Path("/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"),
    Path("/System/Library/Fonts/PingFang.ttc"),
)

USAGE: str = """用法：
  python scripts/mark_page_network.py <截图目录> [--full] [--font <中文字体路径>]
  python scripts/mark_page_network.py <截图目录> --single <编号> [--font <字体路径>]
  python scripts/mark_page_network.py <截图目录> --only <编号1,编号2,...>
  python scripts/mark_page_network.py <截图目录> --apply [--single <编号> | --only <编号1,编号2,...>]
  python scripts/mark_page_network.py --list-order

说明：
  <截图目录> 下放置 1.png ~ 30.png（1920×1080），脚本输出到 <截图目录>/mark/。
  默认全测（1~30 全部处理）；--full/--all 显式全测；
  --single N / --only N,M 只测试指定编号的截图（未提供的其他编号不报错）；
  --reset-tune  丢弃已改的微调文件，按正式代码重新导出所选界面的 tune 数据；
  --apply       把 <截图目录>/mark/tune 中修改后的坐标应用到正式代码对应常量；
  --list-order  打印 1.png ~ 30.png 对应的界面顺序；
  --font        指定支持中文的字体文件（默认自动查找微软雅黑/黑体/Noto 等）。

微调数据：
  每个界面在 <截图目录>/mark/tune/<编号>/ 下有两个独立文件：
  anchors.json（界面判定区域）和 actions.json（点击/滚轮动作点）。
  首次运行自动从正式代码导出；手工修改坐标后重新运行即可按修改后的数据出图。"""


class BoxKind(Enum):
    CONDITION = "condition"
    EXCLUSION = "exclusion"


class PointKind(Enum):
    CLICK = "click"
    SCROLL = "scroll"


@dataclass(frozen=True, slots=True)
class RegionMark:
    kind: BoxKind
    anchor_id: str
    condition_id: str
    region: OcrRegion
    matcher_text: str
    source_ref: str


@dataclass(frozen=True, slots=True)
class PointMark:
    kind: PointKind
    x: int
    y: int
    notches: int
    transition_id: str
    action_id: str
    step_index: int
    step_count: int
    description: str
    targets: str
    source_ref: str
    notches_source_ref: str


@dataclass(frozen=True, slots=True)
class PageMarks:
    regions: tuple[RegionMark, ...]
    points: tuple[PointMark, ...]
    notes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SourceIndex:
    region_by_id: dict[int, str]
    region_by_ref: dict[str, OcrRegion]
    point_by_id: dict[int, str]
    point_by_ref: dict[str, DesignPoint]
    int_by_ref: dict[str, int]


@dataclass(frozen=True, slots=True)
class TuneAnchorUsage:
    box_kind: str
    anchor_id: str
    condition_id: str
    matcher: str


@dataclass(frozen=True, slots=True)
class TuneAnchorItem:
    source_ref: str
    x0: int
    y0: int
    x1: int
    y1: int
    usages: tuple[TuneAnchorUsage, ...]


@dataclass(frozen=True, slots=True)
class TuneAnchorFile:
    schema_version: int
    page_number: int
    page_id: str
    description: str
    items: tuple[TuneAnchorItem, ...]


@dataclass(frozen=True, slots=True)
class TuneActionUsage:
    transition_id: str
    action_id: str
    step_index: int
    step_count: int
    description: str
    targets: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TuneActionItem:
    point_kind: str
    source_ref: str
    x: int
    y: int
    notches: int
    notches_source_ref: str
    usages: tuple[TuneActionUsage, ...]


@dataclass(frozen=True, slots=True)
class TuneActionFile:
    schema_version: int
    page_number: int
    page_id: str
    description: str
    items: tuple[TuneActionItem, ...]


@dataclass(frozen=True, slots=True)
class TunePageFiles:
    anchor_file: TuneAnchorFile
    action_file: TuneActionFile
    created_anchor: bool
    created_action: bool


@dataclass(frozen=True, slots=True)
class LabelLine:
    text: str
    color: tuple[int, int, int]


@dataclass(frozen=True, slots=True)
class LabelBlock:
    lines: tuple[LabelLine, ...]
    font: ImageFont.FreeTypeFont
    width: int
    height: int
    line_height: int


@dataclass(frozen=True, slots=True)
class CliOptions:
    target_dir: Path | None
    font_path: Path | None
    list_order: bool
    show_help: bool
    only_pages: tuple[int, ...]
    apply: bool
    reset_tune: bool


Rect = tuple[int, int, int, int]


def _validate_page_order() -> None:
    if len(PAGE_ORDER) != 30:
        raise RuntimeError(f"PAGE_ORDER 必须包含 30 个界面，当前为 {len(PAGE_ORDER)}")
    expected: set[PageId] = set(PAGE_GRAPH.pages)
    actual: set[PageId] = set(PAGE_ORDER)
    if actual != expected:
        missing: str = ", ".join(sorted(pid.value for pid in expected - actual))
        extra: str = ", ".join(sorted(pid.value for pid in actual - expected))
        raise RuntimeError(f"PAGE_ORDER 与 PAGE_GRAPH 不一致：缺少[{missing}] 多余[{extra}]")


def _format_order_text() -> str:
    lines: list[str] = ["编号\t截图\tPageId\t界面描述"]
    for number, page_id in enumerate(PAGE_ORDER, start=1):
        spec: PageSpec = PAGE_GRAPH.pages[page_id]
        lines.append(f"{number}\t{number}.png\t{page_id.value}\t{spec.description}")
    return "\n".join(lines)


def _write_order_file(directory: Path) -> None:
    (directory / "order.txt").write_text(
        _format_order_text() + "\n", encoding="utf-8"
    )


def _format_matcher(matcher: TextMatcher) -> str:
    return f"{matcher.mode.value}「{matcher.pattern}」"


def _key_label(virtual_key: int) -> str:
    if 0x20 <= virtual_key <= 0x7E:
        return f"VK 0x{virtual_key:02X}（{chr(virtual_key)}）"
    return f"VK 0x{virtual_key:02X}"


def _build_source_index() -> SourceIndex:
    region_by_id: dict[int, str] = {}
    region_by_ref: dict[str, OcrRegion] = {}
    for name in dir(quick_probe_module):
        if not name.endswith("_QUICK_REGION"):
            continue
        value = getattr(quick_probe_module, name)
        if isinstance(value, OcrRegion):
            ref = f"quick_probe.{name}"
            region_by_id[id(value)] = ref
            region_by_ref[ref] = value
    for name in dir(catalog_module):
        if not name.startswith("_") or not name.endswith("_QUICK_REGION"):
            continue
        value = getattr(catalog_module, name)
        if isinstance(value, OcrRegion):
            ref = f"catalog.{name}"
            region_by_id[id(value)] = ref
            region_by_ref[ref] = value

    point_by_id: dict[int, str] = {}
    point_by_ref: dict[str, DesignPoint] = {}
    for name in dir(layout_module):
        value = getattr(layout_module, name)
        if isinstance(value, DesignPoint):
            ref = f"layout.{name}"
            point_by_id[id(value)] = ref
            point_by_ref[ref] = value
    for mapping_name, prefix in (
        ("_TARGET_POINTS", "layout.UiTarget"),
        ("_VENUE_POINTS", "layout.Venue"),
        ("_GROUP_ROW_POINTS", "layout.InstrumentGroup"),
    ):
        mapping = getattr(layout_module, mapping_name)
        for key, point in mapping.items():
            if not isinstance(point, DesignPoint):
                continue
            ref = f"{prefix}.{key.name}"
            point_by_id[id(point)] = ref
            point_by_ref[ref] = point

    int_by_ref: dict[str, int] = {}
    for name in dir(layout_module):
        if not name.startswith("_"):
            continue
        value = getattr(layout_module, name)
        if isinstance(value, int) and not isinstance(value, bool):
            int_by_ref[f"layout.{name}"] = value

    for page_id, page_spec in PAGE_GRAPH.pages.items():
        for anchor in page_spec.anchors:
            for condition in {
                *anchor.local_conditions,
                *anchor.local_exclusions,
            }:
                if id(condition.region) not in region_by_id:
                    raise RuntimeError(
                        f"无法定位界面 {page_id.value} / {condition.condition_id} "
                        "区域对应的正式代码常量"
                    )
        for transition in (*page_spec.next_pages, *page_spec.recovery_edges):
            if transition.action is None:
                continue
            for step in transition.action.steps:
                if isinstance(step, (ClickAction, ScrollAction)):
                    if id(step.point) not in point_by_id:
                        raise RuntimeError(
                            f"无法定位跳转 {transition.transition_id} 的动作点对应的"
                            "正式代码常量"
                        )
    return SourceIndex(
        region_by_id=region_by_id,
        region_by_ref=region_by_ref,
        point_by_id=point_by_id,
        point_by_ref=point_by_ref,
        int_by_ref=int_by_ref,
    )


def _region_source_ref(region: OcrRegion, index: SourceIndex) -> str:
    ref: str | None = index.region_by_id.get(id(region))
    if ref is None:
        raise RuntimeError(f"未能定位 OcrRegion 对应的正式代码常量：{region}")
    return ref


def _point_source_ref(point: DesignPoint, index: SourceIndex) -> str:
    ref: str | None = index.point_by_id.get(id(point))
    if ref is None:
        raise RuntimeError(f"未能定位动作点对应的正式代码常量：({point.x}, {point.y})")
    return ref


def _scroll_notches_source_ref(action_id: PageActionId) -> str:
    if action_id is PageActionId.GAME_MAIN_CITY_LIFE_OPEN_AUCTION_HOME:
        return CITY_LIFE_SCROLL_NOTCHES_REF
    raise RuntimeError(f"滚动动作 {action_id.value} 尚未定义滚轮格数来源常量")


def _collect_page_marks(spec: PageSpec, index: SourceIndex) -> PageMarks:
    regions: list[RegionMark] = []
    points: list[PointMark] = []
    notes: list[str] = []

    for anchor in spec.anchors:
        for condition in anchor.local_conditions:
            regions.append(
                RegionMark(
                    kind=BoxKind.CONDITION,
                    anchor_id=anchor.anchor_id,
                    condition_id=condition.condition_id,
                    region=condition.region,
                    matcher_text=_format_matcher(condition.matcher),
                    source_ref=_region_source_ref(condition.region, index),
                )
            )
        for exclusion in anchor.local_exclusions:
            regions.append(
                RegionMark(
                    kind=BoxKind.EXCLUSION,
                    anchor_id=anchor.anchor_id,
                    condition_id=exclusion.condition_id,
                    region=exclusion.region,
                    matcher_text=_format_matcher(exclusion.matcher),
                    source_ref=_region_source_ref(exclusion.region, index),
                )
            )
        for full_condition in anchor.full_conditions:
            notes.append(
                f"全图兜底 [{anchor.anchor_id} / {full_condition.condition_id}]："
                f"{_format_matcher(full_condition.matcher)}"
            )
        if anchor.review_note:
            notes.append(f"锚点批注 [{anchor.anchor_id}]：{anchor.review_note}")

    transitions: list[TransitionSpec] = list(spec.next_pages) + list(
        spec.recovery_edges
    )
    for transition in transitions:
        targets: str = " / ".join(target.value for target in transition.targets)
        if transition.review_note:
            notes.append(f"边批注 [{transition.transition_id}]：{transition.review_note}")
        if transition.action is None:
            notes.append(
                f"无动作/纯等待 [{transition.transition_id} → {targets}]："
                f"{transition.description}"
            )
            continue
        action: ActionSpec = transition.action
        step_count: int = len(action.steps)
        for step_index, step in enumerate(action.steps, start=1):
            if isinstance(step, ClickAction):
                points.append(
                    PointMark(
                        kind=PointKind.CLICK,
                        x=step.point.x,
                        y=step.point.y,
                        notches=0,
                        transition_id=transition.transition_id,
                        action_id=action.action_id.value,
                        step_index=step_index,
                        step_count=step_count,
                        description=transition.description,
                        targets=targets,
                        source_ref=_point_source_ref(step.point, index),
                        notches_source_ref="",
                    )
                )
            elif isinstance(step, ScrollAction):
                points.append(
                    PointMark(
                        kind=PointKind.SCROLL,
                        x=step.point.x,
                        y=step.point.y,
                        notches=step.notches,
                        transition_id=transition.transition_id,
                        action_id=action.action_id.value,
                        step_index=step_index,
                        step_count=step_count,
                        description=transition.description,
                        targets=targets,
                        source_ref=_point_source_ref(step.point, index),
                        notches_source_ref=_scroll_notches_source_ref(
                            action.action_id
                        ),
                    )
                )
            elif isinstance(step, KeyAction):
                notes.append(
                    f"按键步骤 [{transition.transition_id} → {targets}] "
                    f"第 {step_index}/{step_count} 步：{_key_label(step.virtual_key)}；"
                    f"{transition.description}"
                )
            elif isinstance(step, PauseAction):
                notes.append(
                    f"停顿步骤 [{transition.transition_id}] 第 {step_index}/{step_count} 步："
                    f"停 {step.seconds:g} 秒"
                )
            else:
                raise RuntimeError(f"未知元动作类型：{type(step).__name__}")

    return PageMarks(
        regions=tuple(regions),
        points=tuple(points),
        notes=tuple(notes),
    )


def _tune_readme_text() -> str:
    return """本目录由 scripts/mark_page_network.py 自动维护：每个界面一个子目录，内含两个独立文件。

文件说明：
- anchors.json：界面判定（标点）区域数据；
  x0/y0/x1/y1 为 1920×1080 设计像素坐标（左上包含、右下不包含，与 OcrRegion 一致）。
  红色框=condition 局部判定；橙色虚线框=exclusion 局部排除。
- actions.json：界面跳转动作点数据（与判定区域分开存放）；
  click 项：x/y 为点击点；scroll 项：x/y 为滚轮点，notches 为滚轮格数。
- 其他字段（usages/description/matcher/source_ref 等）是核对提示与正式代码来源，
  手工微调坐标时一般只需修改 anchors.json 的 x0/y0/x1/y1、actions.json 的 x/y（及 notches）。

使用流程：
1. 首次运行脚本会自动从正式代码导出本目录；手工修改坐标后重新运行脚本，
   即可按修改后的数据重新生成 mark/<编号>-mark.png。
   python scripts/mark_page_network.py <截图目录>
   python scripts/mark_page_network.py <截图目录> --single <编号>
2. source_ref 对应正式代码中的坐标常量（catalog/quick_probe/layout）。
   多个界面或同一界面的多个动作可能共享同一个 source_ref；如果修改了共享坐标，
   请保证所有引用它的文件写成同一个新值，否则 --apply 会报冲突并拒绝修改。
3. 确认微调无误后应用到正式代码：
   python scripts/mark_page_network.py <截图目录> --apply
   python scripts/mark_page_network.py <截图目录> --apply --single <编号>
   --apply 会校验坐标范围与共享引用冲突，写回正式源码常量，并同步本目录中
   所有引用同一 source_ref 的文件。
4. 想丢弃微调、恢复正式代码当前值并重新导出：加 --reset-tune 运行脚本。
5. 应用后建议用 git diff 检查正式代码改动，并重新跑脚本核对标记图。
"""


def _validate_region_coords(x0: int, y0: int, x1: int, y1: int, label: str) -> None:
    if not (0 <= x0 < x1 <= DESIGN_WIDTH):
        raise ValueError(
            f"{label} 区域 x 范围无效：需 0 <= x0 < x1 <= {DESIGN_WIDTH}，"
            f"实际 x0={x0}, x1={x1}"
        )
    if not (0 <= y0 < y1 <= DESIGN_HEIGHT):
        raise ValueError(
            f"{label} 区域 y 范围无效：需 0 <= y0 < y1 <= {DESIGN_HEIGHT}，"
            f"实际 y0={y0}, y1={y1}"
        )


def _validate_action_coords(x: int, y: int, label: str) -> None:
    if not (0 <= x < DESIGN_WIDTH) or not (0 <= y < DESIGN_HEIGHT):
        raise ValueError(
            f"{label} 动作点超出画面：({x}, {y})，允许范围 "
            f"x=0..{DESIGN_WIDTH - 1}, y=0..{DESIGN_HEIGHT - 1}"
        )


def _validate_notches(notches: int, label: str) -> None:
    if notches == 0 or abs(notches) > 80:
        raise ValueError(f"{label} 滚轮格数必须在 -80..-1 或 1..80：{notches}")


def _json_int(value, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} 必须是整数：{value!r}")
    return value


def _json_str(value, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} 必须是非空字符串：{value!r}")
    return value


def _anchor_file_from_marks(
    number: int, spec: PageSpec, marks: PageMarks
) -> TuneAnchorFile:
    grouped: dict[str, list[RegionMark]] = {}
    for mark in marks.regions:
        existing: list[RegionMark] | None = grouped.get(mark.source_ref)
        if existing is None:
            grouped[mark.source_ref] = [mark]
        else:
            existing.append(mark)
    items: list[TuneAnchorItem] = []
    for source_ref, group in grouped.items():
        first: RegionMark = group[0]
        region: OcrRegion = first.region
        usages: list[TuneAnchorUsage] = []
        seen: set[tuple[str, str, str, str]] = set()
        for mark in group:
            key: tuple[str, str, str, str] = (
                mark.kind.value,
                mark.anchor_id,
                mark.condition_id,
                mark.matcher_text,
            )
            if key in seen:
                continue
            seen.add(key)
            usages.append(
                TuneAnchorUsage(
                    box_kind=mark.kind.value,
                    anchor_id=mark.anchor_id,
                    condition_id=mark.condition_id,
                    matcher=mark.matcher_text,
                )
            )
        items.append(
            TuneAnchorItem(
                source_ref=source_ref,
                x0=region.x0,
                y0=region.y0,
                x1=region.x1,
                y1=region.y1,
                usages=tuple(usages),
            )
        )
    return TuneAnchorFile(
        schema_version=TUNE_SCHEMA_VERSION,
        page_number=number,
        page_id=spec.page_id.value,
        description=spec.description,
        items=tuple(items),
    )


def _action_file_from_marks(
    number: int, spec: PageSpec, marks: PageMarks
) -> TuneActionFile:
    grouped: dict[str, list[PointMark]] = {}
    for mark in marks.points:
        existing: list[PointMark] | None = grouped.get(mark.source_ref)
        if existing is None:
            grouped[mark.source_ref] = [mark]
        else:
            existing.append(mark)
    items: list[TuneActionItem] = []
    for source_ref, group in grouped.items():
        first: PointMark = group[0]
        usages: list[TuneActionUsage] = []
        seen: set[tuple[str, str, int]] = set()
        for mark in group:
            if mark.kind is not first.kind:
                raise RuntimeError(f"同一坐标来源 {source_ref} 混用了点击和滚轮动作")
            if mark.notches != first.notches:
                raise RuntimeError(f"同一坐标来源 {source_ref} 的滚轮格数不一致")
            key: tuple[str, str, int] = (
                mark.transition_id,
                mark.action_id,
                mark.step_index,
            )
            if key in seen:
                continue
            seen.add(key)
            usages.append(
                TuneActionUsage(
                    transition_id=mark.transition_id,
                    action_id=mark.action_id,
                    step_index=mark.step_index,
                    step_count=mark.step_count,
                    description=mark.description,
                    targets=tuple(mark.targets.split(" / ")),
                )
            )
        items.append(
            TuneActionItem(
                point_kind=first.kind.value,
                source_ref=source_ref,
                x=first.x,
                y=first.y,
                notches=first.notches,
                notches_source_ref=first.notches_source_ref,
                usages=tuple(usages),
            )
        )
    return TuneActionFile(
        schema_version=TUNE_SCHEMA_VERSION,
        page_number=number,
        page_id=spec.page_id.value,
        description=spec.description,
        items=tuple(items),
    )


def _write_tune_page(
    page_dir: Path, anchor_file: TuneAnchorFile, action_file: TuneActionFile
) -> None:
    page_dir.mkdir(parents=True, exist_ok=True)
    anchor_payload = asdict(anchor_file)
    action_payload = asdict(action_file)
    for item in action_payload.get("items", []):
        if isinstance(item, dict) and item.get("point_kind") == "click":
            item.pop("notches", None)
            item.pop("notches_source_ref", None)
    (page_dir / "anchors.json").write_text(
        json.dumps(anchor_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (page_dir / "actions.json").write_text(
        json.dumps(action_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _ensure_tune_readme(tune_root: Path) -> None:
    tune_root.mkdir(parents=True, exist_ok=True)
    readme_path: Path = tune_root / TUNE_README_NAME
    if not readme_path.is_file():
        readme_path.write_text(_tune_readme_text(), encoding="utf-8")


def _load_anchor_file(
    path: Path, spec: PageSpec, number: int, index: SourceIndex
) -> TuneAnchorFile:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} JSON 解析失败：{exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"{path} 根节点必须是 JSON 对象")
    if raw.get("schema_version") != TUNE_SCHEMA_VERSION:
        raise ValueError(f"{path} schema_version 必须为 {TUNE_SCHEMA_VERSION}")
    if raw.get("page_number") != number or raw.get("page_id") != spec.page_id.value:
        raise ValueError(
            f"{path} 的 page_number/page_id 与当前顺序不符："
            f"{raw.get('page_number')}/{raw.get('page_id')}，期望 {number}/{spec.page_id.value}"
        )
    raw_items = raw.get("items")
    if not isinstance(raw_items, list):
        raise ValueError(f"{path} items 必须是数组")
    items: list[TuneAnchorItem] = []
    for item_index, raw_item in enumerate(raw_items):
        label: str = f"{path.name} items[{item_index}]"
        if not isinstance(raw_item, dict):
            raise ValueError(f"{label} 必须是对象")
        source_ref: str = _json_str(raw_item.get("source_ref"), f"{label}.source_ref")
        if source_ref not in index.region_by_ref:
            raise ValueError(
                f"{label}.source_ref 未在正式代码中找到：{source_ref}；"
                "可加 --reset-tune 重新导出"
            )
        x0: int = _json_int(raw_item.get("x0"), f"{label}.x0")
        y0: int = _json_int(raw_item.get("y0"), f"{label}.y0")
        x1: int = _json_int(raw_item.get("x1"), f"{label}.x1")
        y1: int = _json_int(raw_item.get("y1"), f"{label}.y1")
        _validate_region_coords(x0, y0, x1, y1, label)
        raw_usages = raw_item.get("usages")
        if not isinstance(raw_usages, list) or not raw_usages:
            raise ValueError(f"{label}.usages 必须是非空数组")
        usages: list[TuneAnchorUsage] = []
        for usage_index, raw_usage in enumerate(raw_usages):
            u_label: str = f"{label}.usages[{usage_index}]"
            if not isinstance(raw_usage, dict):
                raise ValueError(f"{u_label} 必须是对象")
            box_kind: str = _json_str(raw_usage.get("box_kind"), f"{u_label}.box_kind")
            if box_kind not in (BoxKind.CONDITION.value, BoxKind.EXCLUSION.value):
                raise ValueError(f"{u_label}.box_kind 非法：{box_kind}")
            usages.append(
                TuneAnchorUsage(
                    box_kind=box_kind,
                    anchor_id=_json_str(raw_usage.get("anchor_id"), f"{u_label}.anchor_id"),
                    condition_id=_json_str(
                        raw_usage.get("condition_id"), f"{u_label}.condition_id"
                    ),
                    matcher=_json_str(raw_usage.get("matcher"), f"{u_label}.matcher"),
                )
            )
        items.append(
            TuneAnchorItem(
                source_ref=source_ref,
                x0=x0,
                y0=y0,
                x1=x1,
                y1=y1,
                usages=tuple(usages),
            )
        )
    return TuneAnchorFile(
        schema_version=TUNE_SCHEMA_VERSION,
        page_number=number,
        page_id=spec.page_id.value,
        description=str(raw.get("description", spec.description)),
        items=tuple(items),
    )


def _load_action_file(
    path: Path, spec: PageSpec, number: int, index: SourceIndex
) -> TuneActionFile:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path} JSON 解析失败：{exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"{path} 根节点必须是 JSON 对象")
    if raw.get("schema_version") != TUNE_SCHEMA_VERSION:
        raise ValueError(f"{path} schema_version 必须为 {TUNE_SCHEMA_VERSION}")
    if raw.get("page_number") != number or raw.get("page_id") != spec.page_id.value:
        raise ValueError(
            f"{path} 的 page_number/page_id 与当前顺序不符："
            f"{raw.get('page_number')}/{raw.get('page_id')}，期望 {number}/{spec.page_id.value}"
        )
    raw_items = raw.get("items")
    if not isinstance(raw_items, list):
        raise ValueError(f"{path} items 必须是数组")
    items: list[TuneActionItem] = []
    for item_index, raw_item in enumerate(raw_items):
        label: str = f"{path.name} items[{item_index}]"
        if not isinstance(raw_item, dict):
            raise ValueError(f"{label} 必须是对象")
        point_kind: str = _json_str(raw_item.get("point_kind"), f"{label}.point_kind")
        if point_kind not in (PointKind.CLICK.value, PointKind.SCROLL.value):
            raise ValueError(f"{label}.point_kind 非法：{point_kind}")
        source_ref: str = _json_str(raw_item.get("source_ref"), f"{label}.source_ref")
        if source_ref not in index.point_by_ref:
            raise ValueError(
                f"{label}.source_ref 未在正式代码中找到：{source_ref}；"
                "可加 --reset-tune 重新导出"
            )
        x: int = _json_int(raw_item.get("x"), f"{label}.x")
        y: int = _json_int(raw_item.get("y"), f"{label}.y")
        _validate_action_coords(x, y, label)
        notches: int = 0
        notches_source_ref: str = ""
        if point_kind == PointKind.SCROLL.value:
            notches = _json_int(raw_item.get("notches"), f"{label}.notches")
            _validate_notches(notches, label)
            notches_source_ref = _json_str(
                raw_item.get("notches_source_ref"), f"{label}.notches_source_ref"
            )
            if notches_source_ref not in index.int_by_ref:
                raise ValueError(
                    f"{label}.notches_source_ref 未在正式代码中找到：{notches_source_ref}"
                )
        raw_usages = raw_item.get("usages")
        if not isinstance(raw_usages, list) or not raw_usages:
            raise ValueError(f"{label}.usages 必须是非空数组")
        usages: list[TuneActionUsage] = []
        for usage_index, raw_usage in enumerate(raw_usages):
            u_label: str = f"{label}.usages[{usage_index}]"
            if not isinstance(raw_usage, dict):
                raise ValueError(f"{u_label} 必须是对象")
            raw_targets = raw_usage.get("targets")
            if not isinstance(raw_targets, list) or not raw_targets:
                raise ValueError(f"{u_label}.targets 必须是非空数组")
            targets: list[str] = []
            for target_index, raw_target in enumerate(raw_targets):
                targets.append(
                    _json_str(raw_target, f"{u_label}.targets[{target_index}]")
                )
            usages.append(
                TuneActionUsage(
                    transition_id=_json_str(
                        raw_usage.get("transition_id"), f"{u_label}.transition_id"
                    ),
                    action_id=_json_str(
                        raw_usage.get("action_id"), f"{u_label}.action_id"
                    ),
                    step_index=_json_int(
                        raw_usage.get("step_index"), f"{u_label}.step_index"
                    ),
                    step_count=_json_int(
                        raw_usage.get("step_count"), f"{u_label}.step_count"
                    ),
                    description=_json_str(
                        raw_usage.get("description"), f"{u_label}.description"
                    ),
                    targets=tuple(targets),
                )
            )
        items.append(
            TuneActionItem(
                point_kind=point_kind,
                source_ref=source_ref,
                x=x,
                y=y,
                notches=notches,
                notches_source_ref=notches_source_ref,
                usages=tuple(usages),
            )
        )
    return TuneActionFile(
        schema_version=TUNE_SCHEMA_VERSION,
        page_number=number,
        page_id=spec.page_id.value,
        description=str(raw.get("description", spec.description)),
        items=tuple(items),
    )


def _marks_from_tune(
    code_marks: PageMarks,
    anchor_file: TuneAnchorFile,
    action_file: TuneActionFile,
) -> PageMarks:
    regions: list[RegionMark] = []
    for item in anchor_file.items:
        region: OcrRegion = OcrRegion(item.x0, item.y0, item.x1, item.y1)
        for usage in item.usages:
            regions.append(
                RegionMark(
                    kind=BoxKind(usage.box_kind),
                    anchor_id=usage.anchor_id,
                    condition_id=usage.condition_id,
                    region=region,
                    matcher_text=usage.matcher,
                    source_ref=item.source_ref,
                )
            )
    points: list[PointMark] = []
    for item in action_file.items:
        kind: PointKind = PointKind(item.point_kind)
        for usage in item.usages:
            points.append(
                PointMark(
                    kind=kind,
                    x=item.x,
                    y=item.y,
                    notches=item.notches,
                    transition_id=usage.transition_id,
                    action_id=usage.action_id,
                    step_index=usage.step_index,
                    step_count=usage.step_count,
                    description=usage.description,
                    targets=" / ".join(usage.targets),
                    source_ref=item.source_ref,
                    notches_source_ref=item.notches_source_ref,
                )
            )
    return PageMarks(
        regions=tuple(regions),
        points=tuple(points),
        notes=code_marks.notes,
    )


def _ensure_tune_page(
    tune_root: Path,
    number: int,
    spec: PageSpec,
    code_marks: PageMarks,
    index: SourceIndex,
    reset_tune: bool,
) -> TunePageFiles:
    page_dir: Path = tune_root / str(number)
    anchor_path: Path = page_dir / "anchors.json"
    action_path: Path = page_dir / "actions.json"
    created_anchor: bool = False
    created_action: bool = False

    if reset_tune or not anchor_path.is_file():
        anchor_file: TuneAnchorFile = _anchor_file_from_marks(number, spec, code_marks)
        created_anchor = True
    else:
        anchor_file = _load_anchor_file(anchor_path, spec, number, index)
    if reset_tune or not action_path.is_file():
        action_file: TuneActionFile = _action_file_from_marks(number, spec, code_marks)
        created_action = True
    else:
        action_file = _load_action_file(action_path, spec, number, index)

    if created_anchor or created_action:
        _write_tune_page(page_dir, anchor_file, action_file)
    return TunePageFiles(
        anchor_file=anchor_file,
        action_file=action_file,
        created_anchor=created_anchor,
        created_action=created_action,
    )


def _group_region_marks(marks: Sequence[RegionMark]) -> list[list[RegionMark]]:
    groups: dict[tuple[BoxKind, int, int, int, int], list[RegionMark]] = {}
    for mark in marks:
        key: tuple[BoxKind, int, int, int, int] = (
            mark.kind,
            mark.region.x0,
            mark.region.y0,
            mark.region.x1,
            mark.region.y1,
        )
        existing: list[RegionMark] | None = groups.get(key)
        if existing is None:
            groups[key] = [mark]
        else:
            existing.append(mark)
    return list(groups.values())


def _group_point_marks(marks: Sequence[PointMark]) -> list[list[PointMark]]:
    groups: dict[tuple[PointKind, int, int], list[PointMark]] = {}
    for mark in marks:
        key: tuple[PointKind, int, int] = (mark.kind, mark.x, mark.y)
        existing: list[PointMark] | None = groups.get(key)
        if existing is None:
            groups[key] = [mark]
        else:
            existing.append(mark)
    return list(groups.values())


def _text_width(
    draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont
) -> int:
    bbox: tuple[int, int, int, int] = draw.textbbox((0, 0), text, font=font)
    return int(bbox[2] - bbox[0])


def _line_height(draw: ImageDraw.ImageDraw, font: ImageFont.FreeTypeFont) -> int:
    bbox: tuple[int, int, int, int] = draw.textbbox((0, 0), "国Ag", font=font)
    return max(16, int(bbox[3] - bbox[1]) + 5)


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    color: tuple[int, int, int],
    font: ImageFont.FreeTypeFont,
    max_width: int,
) -> list[LabelLine]:
    lines: list[LabelLine] = []
    raw_lines: list[str] = text.splitlines()
    if not raw_lines:
        raw_lines = [""]
    for raw_line in raw_lines:
        if raw_line == "":
            lines.append(LabelLine("", color))
            continue
        current: str = ""
        for char in raw_line:
            candidate: str = current + char
            if current and _text_width(draw, candidate, font) > max_width:
                lines.append(LabelLine(current, color))
                current = char
            else:
                current = candidate
        if current:
            lines.append(LabelLine(current, color))
    return lines


def _make_block(
    draw: ImageDraw.ImageDraw,
    lines: Sequence[LabelLine],
    font: ImageFont.FreeTypeFont,
) -> LabelBlock:
    line_height: int = _line_height(draw, font)
    max_text_width: int = 0
    for line in lines:
        width: int = _text_width(draw, line.text, font)
        if width > max_text_width:
            max_text_width = width
    width_out: int = max_text_width + 2 * PADDING_X
    height_out: int = len(lines) * line_height + 2 * PADDING_Y
    return LabelBlock(
        lines=tuple(lines),
        font=font,
        width=width_out,
        height=height_out,
        line_height=line_height,
    )


def _draw_block(
    draw: ImageDraw.ImageDraw, block: LabelBlock, rect: Rect
) -> None:
    x: int = rect[0]
    y: int = rect[1]
    draw.rectangle(
        [x, y, x + block.width - 1, y + block.height - 1],
        fill=(0, 0, 0, 208),
        outline=(195, 205, 220, 255),
    )
    for index, line in enumerate(block.lines):
        draw.text(
            (x + PADDING_X, y + PADDING_Y + index * block.line_height),
            line.text,
            font=block.font,
            fill=line.color + (255,),
        )


def _clamp_rect(
    x: int, y: int, width: int, height: int, image_width: int, image_height: int
) -> Rect:
    max_x: int = max(0, image_width - width)
    max_y: int = max(0, image_height - height)
    clamped_x: int = max(0, min(x, max_x))
    clamped_y: int = max(0, min(y, max_y))
    return (clamped_x, clamped_y, clamped_x + width, clamped_y + height)


def _overlap_area(a: Rect, b: Rect) -> int:
    x0: int = max(a[0], b[0])
    y0: int = max(a[1], b[1])
    x1: int = min(a[2], b[2])
    y1: int = min(a[3], b[3])
    if x1 <= x0 or y1 <= y0:
        return 0
    return (x1 - x0) * (y1 - y0)


def _overlap_total(rect: Rect, obstacles: Sequence[Rect]) -> int:
    total: int = 0
    for obstacle in obstacles:
        total += _overlap_area(rect, obstacle)
    return total


def _axis_positions(start: int, end: int, step: int) -> list[int]:
    if end <= start:
        return [start]
    positions: list[int] = []
    value: int = start
    while value < end:
        positions.append(value)
        value += step
    if positions[-1] != end:
        positions.append(end)
    return positions


def _place_block(
    candidates: Sequence[tuple[int, int]],
    block: LabelBlock,
    obstacles: Sequence[Rect],
    image_width: int,
    image_height: int,
    focus_x: int,
    focus_y: int,
) -> Rect:
    best_zero_rect: Rect | None = None
    best_zero_distance: int = 0
    best_rect: Rect | None = None
    best_score: int = -1
    best_distance: int = 0

    def consider(x: int, y: int) -> bool:
        nonlocal best_zero_rect, best_zero_distance, best_rect, best_score
        nonlocal best_distance
        rect: Rect = _clamp_rect(
            x, y, block.width, block.height, image_width, image_height
        )
        score: int = _overlap_total(rect, obstacles)
        center_x: int = (rect[0] + rect[2]) // 2
        center_y: int = (rect[1] + rect[3]) // 2
        distance: int = (center_x - focus_x) ** 2 + (center_y - focus_y) ** 2
        if score == 0:
            if best_zero_rect is None or distance < best_zero_distance:
                best_zero_rect = rect
                best_zero_distance = distance
            return True
        if (
            best_rect is None
            or score < best_score
            or (score == best_score and distance < best_distance)
        ):
            best_rect = rect
            best_score = score
            best_distance = distance
        return False

    for x, y in candidates:
        if consider(x, y):
            return best_zero_rect if best_zero_rect is not None else _clamp_rect(
                x, y, block.width, block.height, image_width, image_height
            )

    max_x: int = max(MARGIN, image_width - block.width - MARGIN)
    max_y: int = max(MARGIN, image_height - block.height - MARGIN)
    for y in _axis_positions(MARGIN, max_y, 28):
        for x in _axis_positions(MARGIN, max_x, 28):
            consider(x, y)

    if best_zero_rect is not None:
        return best_zero_rect
    if best_rect is not None:
        return best_rect
    return _clamp_rect(0, 0, block.width, block.height, image_width, image_height)


def _corner_candidates(
    block_width: int, block_height: int, image_width: int, image_height: int
) -> list[tuple[int, int]]:
    max_x: int = image_width - block_width - MARGIN
    max_y: int = image_height - block_height - MARGIN
    center_x: int = (image_width - block_width) // 2
    center_y: int = (image_height - block_height) // 2
    return [
        (MARGIN, MARGIN),
        (max_x, MARGIN),
        (MARGIN, max_y),
        (max_x, max_y),
        (center_x, MARGIN),
        (center_x, max_y),
        (MARGIN, center_y),
        (max_x, center_y),
    ]


def _box_label_candidates(
    region: OcrRegion, block: LabelBlock
) -> list[tuple[int, int]]:
    x0: int = region.x0
    y0: int = region.y0
    x1: int = region.x1
    y1: int = region.y1
    width: int = block.width
    height: int = block.height
    return [
        (x0, y0 - height - 8),
        (x0, y1 + 8),
        (x1 + 8, y0),
        (x0 - width - 8, y0),
        (x0 + 5, y0 + 5),
        (x0 + 5, y1 - height - 5),
    ]


def _point_label_candidates(
    x: int, y: int, block: LabelBlock
) -> list[tuple[int, int]]:
    width: int = block.width
    height: int = block.height
    gap: int = 26
    return [
        (x + gap, y - height // 2),
        (x - width - gap, y - height // 2),
        (x - width // 2, y - height - gap),
        (x - width // 2, y + gap),
        (x + gap, y + gap),
        (x - width - gap, y + gap),
        (x + gap, y - height - gap),
        (x - width - gap, y - height - gap),
    ]


def _draw_solid_region(
    draw: ImageDraw.ImageDraw, region: OcrRegion, color: tuple[int, int, int]
) -> None:
    x0: int = region.x0
    y0: int = region.y0
    x1: int = region.x1 - 1
    y1: int = region.y1 - 1
    draw.rectangle([x0, y0, x1, y1], outline=(0, 0, 0, 235), width=6)
    draw.rectangle([x0, y0, x1, y1], outline=color + (255,), width=3)


def _draw_dashed_region(
    draw: ImageDraw.ImageDraw, region: OcrRegion, color: tuple[int, int, int]
) -> None:
    """绘制局部排除框；所有像素严格落在 OcrRegion 的精确像素范围内。"""
    left: int = region.x0
    top: int = region.y0
    right: int = region.x1 - 1
    bottom: int = region.y1 - 1
    draw.rectangle([left, top, right, bottom], outline=(0, 0, 0, 220), width=5)
    thickness: int = 3
    dash: int = 12
    gap: int = 7
    x: int = left
    while x <= right:
        segment_end: int = min(x + dash - 1, right)
        draw.rectangle(
            [x, top, segment_end, min(top + thickness - 1, bottom)],
            fill=color + (255,),
        )
        draw.rectangle(
            [x, max(bottom - thickness + 1, top), segment_end, bottom],
            fill=color + (255,),
        )
        x = segment_end + gap + 1
    y: int = top
    while y <= bottom:
        segment_end: int = min(y + dash - 1, bottom)
        draw.rectangle(
            [left, y, min(left + thickness - 1, right), segment_end],
            fill=color + (255,),
        )
        draw.rectangle(
            [max(right - thickness + 1, left), y, right, segment_end],
            fill=color + (255,),
        )
        y = segment_end + gap + 1


def _draw_click_marker(
    draw: ImageDraw.ImageDraw, x: int, y: int, color: tuple[int, int, int]
) -> None:
    radius: int = 12
    arm: int = 21
    draw.ellipse(
        (x - radius - 3, y - radius - 3, x + radius + 3, y + radius + 3),
        outline=(0, 0, 0, 235),
        width=5,
    )
    draw.line((x - arm, y, x + arm, y), fill=(0, 0, 0, 235), width=7)
    draw.line((x, y - arm, x, y + arm), fill=(0, 0, 0, 235), width=7)
    draw.ellipse(
        (x - radius, y - radius, x + radius, y + radius),
        outline=color + (255,),
        width=3,
    )
    draw.line((x - arm + 2, y, x + arm - 2, y), fill=color + (255,), width=3)
    draw.line((x, y - arm + 2, x, y + arm - 2), fill=color + (255,), width=3)
    draw.ellipse((x - 4, y - 4, x + 4, y + 4), fill=color + (255,))


def _draw_scroll_marker(
    draw: ImageDraw.ImageDraw, x: int, y: int, color: tuple[int, int, int]
) -> None:
    radius: int = 16
    points: list[tuple[int, int]] = [
        (x, y - radius),
        (x + radius, y),
        (x, y + radius),
        (x - radius, y),
    ]
    closed: list[tuple[int, int]] = points + [points[0]]
    draw.polygon(points, fill=(0, 0, 0, 70))
    draw.line(closed, fill=(0, 0, 0, 235), width=7)
    draw.line(closed, fill=color + (255,), width=3)
    draw.ellipse((x - 3, y - 3, x + 3, y + 3), fill=color + (255,))


def _raw_lines_to_label_lines(
    draw: ImageDraw.ImageDraw,
    raw_lines: Sequence[tuple[str, tuple[int, int, int]]],
    font: ImageFont.FreeTypeFont,
    max_width: int,
) -> list[LabelLine]:
    result: list[LabelLine] = []
    for text, color in raw_lines:
        result.extend(_wrap_text(draw, text, color, font, max_width))
    return result


def _render_marked_image(
    source: Image.Image,
    number: int,
    spec: PageSpec,
    marks: PageMarks,
    data_label: str,
    font_label: ImageFont.FreeTypeFont,
    font_header: ImageFont.FreeTypeFont,
    font_notes: ImageFont.FreeTypeFont,
) -> Image.Image:
    image_width: int = DESIGN_WIDTH
    image_height: int = DESIGN_HEIGHT
    base: Image.Image = source.convert("RGBA")
    overlay: Image.Image = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw: ImageDraw.ImageDraw = ImageDraw.Draw(overlay)

    region_groups: list[list[RegionMark]] = _group_region_marks(marks.regions)
    point_groups: list[list[PointMark]] = _group_point_marks(marks.points)

    obstacles: list[Rect] = []

    for group in region_groups:
        region: OcrRegion = group[0].region
        kind: BoxKind = group[0].kind
        if kind is BoxKind.CONDITION:
            _draw_solid_region(draw, region, COLOR_CONDITION)
        else:
            _draw_dashed_region(draw, region, COLOR_EXCLUSION)
        obstacles.append((region.x0, region.y0, region.x1, region.y1))

    click_point_count: int = 0
    scroll_point_count: int = 0
    for group in point_groups:
        first: PointMark = group[0]
        if first.kind is PointKind.CLICK:
            _draw_click_marker(draw, first.x, first.y, COLOR_CLICK)
            click_point_count += 1
        else:
            _draw_scroll_marker(draw, first.x, first.y, COLOR_SCROLL)
            scroll_point_count += 1
        obstacles.append(
            (first.x - 24, first.y - 24, first.x + 24, first.y + 24)
        )

    header_raw: list[tuple[str, tuple[int, int, int]]] = [
        (
            f"{number}.png    #{number}/{len(PAGE_ORDER)}    {spec.page_id.value}",
            COLOR_WHITE,
        ),
        (
            f"{spec.description}    layer={spec.layer}    safe={spec.is_safe_page}",
            COLOR_MUTED,
        ),
        (f"数据源：{data_label}", COLOR_MUTED),
        (
            "红框=局部判定区域（框与实际截取区域等大）  橙虚线=局部排除区域",
            COLOR_CONDITION,
        ),
        (
            f"绿十字=点击点 {click_point_count} 个  黄菱形=滚轮点 "
            f"{scroll_point_count} 个  无坐标步骤/纯等待见说明",
            COLOR_CLICK,
        ),
    ]
    header_lines: list[LabelLine] = _raw_lines_to_label_lines(
        draw, header_raw, font_header, MAX_HEADER_WIDTH
    )
    header_block: LabelBlock = _make_block(draw, header_lines, font_header)
    header_rect: Rect = _place_block(
        _corner_candidates(
            header_block.width, header_block.height, image_width, image_height
        ),
        header_block,
        obstacles,
        image_width,
        image_height,
        image_width // 2,
        image_height // 2,
    )
    _draw_block(draw, header_block, header_rect)
    obstacles.append(header_rect)

    if marks.notes:
        notes_raw: list[tuple[str, tuple[int, int, int]]] = [
            ("其他判定 / 无坐标动作 / 纯等待", COLOR_NOTE_TITLE)
        ]
        for note in marks.notes:
            notes_raw.append((f"• {note}", COLOR_TEXT))
        notes_lines: list[LabelLine] = _raw_lines_to_label_lines(
            draw, notes_raw, font_notes, MAX_NOTES_WIDTH
        )
        notes_block: LabelBlock = _make_block(draw, notes_lines, font_notes)
        notes_rect: Rect = _place_block(
            _corner_candidates(
                notes_block.width, notes_block.height, image_width, image_height
            ),
            notes_block,
            obstacles,
            image_width,
            image_height,
            image_width // 2,
            image_height // 2,
        )
        _draw_block(draw, notes_block, notes_rect)
        obstacles.append(notes_rect)

    for group in region_groups:
        first_region: RegionMark = group[0]
        region: OcrRegion = first_region.region
        is_condition: bool = first_region.kind is BoxKind.CONDITION
        kind_text: str = "局部判定" if is_condition else "局部排除"
        title_color: tuple[int, int, int] = (
            COLOR_CONDITION if is_condition else COLOR_EXCLUSION
        )
        raw: list[tuple[str, tuple[int, int, int]]] = []
        seen: set[tuple[str, str, str]] = set()
        for mark in group:
            item_key: tuple[str, str, str] = (
                mark.anchor_id,
                mark.condition_id,
                mark.matcher_text,
            )
            if item_key in seen:
                continue
            seen.add(item_key)
            raw.append(
                (
                    f"[{kind_text}] {mark.anchor_id} / {mark.condition_id}："
                    f"{mark.matcher_text}",
                    title_color,
                )
            )
        refs: list[str] = []
        for mark in group:
            if mark.source_ref not in refs:
                refs.append(mark.source_ref)
        raw.append(("来源：" + "、".join(refs), COLOR_MUTED))
        raw.append(
            (
                f"OcrRegion({region.x0}, {region.y0}, {region.x1}, {region.y1})  "
                f"实际截取 {region.width}×{region.height} px",
                COLOR_WHITE,
            )
        )
        label_lines: list[LabelLine] = _raw_lines_to_label_lines(
            draw, raw, font_label, MAX_LABEL_WIDTH
        )
        label_block: LabelBlock = _make_block(draw, label_lines, font_label)
        label_rect: Rect = _place_block(
            _box_label_candidates(region, label_block),
            label_block,
            obstacles,
            image_width,
            image_height,
            (region.x0 + region.x1) // 2,
            (region.y0 + region.y1) // 2,
        )
        _draw_block(draw, label_block, label_rect)
        obstacles.append(label_rect)

    for point_index, group in enumerate(point_groups, start=1):
        first_point: PointMark = group[0]
        is_click: bool = first_point.kind is PointKind.CLICK
        title_color = COLOR_CLICK if is_click else COLOR_SCROLL
        title: str = (
            f"点击点 #{point_index}  ({first_point.x}, {first_point.y})"
            if is_click
            else f"滚轮点 #{point_index}  ({first_point.x}, {first_point.y})"
        )
        raw = [(title, title_color)]
        point_refs: list[str] = []
        for mark in group:
            if mark.source_ref not in point_refs:
                point_refs.append(mark.source_ref)
        source_line: str = "来源：" + "、".join(point_refs)
        if first_point.kind is PointKind.SCROLL and first_point.notches_source_ref:
            source_line += f"；格数来源：{first_point.notches_source_ref}"
        raw.append((source_line, COLOR_MUTED))
        seen_point: set[tuple[str, str, int, int]] = set()
        for mark in group:
            item_key = (
                mark.transition_id,
                mark.action_id,
                mark.step_index,
                mark.notches,
            )
            if item_key in seen_point:
                continue
            seen_point.add(item_key)
            raw.append(
                (
                    f"[{mark.transition_id}] → {mark.targets}",
                    COLOR_WHITE,
                )
            )
            detail: str = (
                f"步骤 {mark.step_index}/{mark.step_count}：{mark.description}"
            )
            if mark.kind is PointKind.SCROLL:
                detail += f"（滚轮 {mark.notches:+d} 格）"
            raw.append((detail, COLOR_TEXT))
        label_lines = _raw_lines_to_label_lines(
            draw, raw, font_label, MAX_LABEL_WIDTH
        )
        label_block = _make_block(draw, label_lines, font_label)
        label_rect = _place_block(
            _point_label_candidates(first_point.x, first_point.y, label_block),
            label_block,
            obstacles,
            image_width,
            image_height,
            first_point.x,
            first_point.y,
        )
        _draw_block(draw, label_block, label_rect)
        obstacles.append(label_rect)

    result: Image.Image = Image.alpha_composite(base, overlay).convert("RGB")
    return result


def _resolve_font_path(override: Path | None) -> Path:
    if override is not None:
        if not override.is_file():
            raise ValueError(f"字体文件不存在：{override}")
        return override
    candidates: list[Path] = []
    windir: str | None = os.environ.get("WINDIR")
    if windir:
        windows_fonts: Path = Path(windir) / "Fonts"
        candidates.extend(
            (
                windows_fonts / "msyh.ttc",
                windows_fonts / "msyhbd.ttc",
                windows_fonts / "simhei.ttf",
                windows_fonts / "simsun.ttc",
            )
        )
    candidates.extend(_FONT_CANDIDATES)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise ValueError(
        "未找到支持中文的字体；请用 --font 指定字体路径，"
        "例如 --font C:\\Windows\\Fonts\\msyh.ttc"
    )


def _load_font(font_path: Path, size: int) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(str(font_path), size=size)
    except OSError as exc:
        raise ValueError(f"加载字体失败：{font_path}：{exc}") from exc


ValueT = TypeVar("ValueT")


def _resolve_updates(
    current_by_ref: Mapping[str, ValueT],
    entries_by_ref: Mapping[str, list[tuple[int, ValueT]]],
    kind_label: str,
) -> tuple[dict[str, ValueT], list[str]]:
    updates: dict[str, ValueT] = {}
    errors: list[str] = []
    for ref, entries in entries_by_ref.items():
        if ref not in current_by_ref:
            errors.append(f"{kind_label} 来源未在正式代码中找到：{ref}")
            continue
        current: ValueT = current_by_ref[ref]
        different: dict[ValueT, list[int]] = {}
        for page_number, value in entries:
            if value == current:
                continue
            bucket: list[int] | None = different.get(value)
            if bucket is None:
                different[value] = [page_number]
            else:
                bucket.append(page_number)
        if not different:
            continue
        if len(different) > 1:
            parts: list[str] = []
            for value, pages in different.items():
                parts.append(f"{value} 来自界面 {sorted(pages)}")
            errors.append(
                f"{kind_label} {ref} 存在多个不同的修改值：" + "；".join(parts)
            )
            continue
        updates[ref] = next(iter(different.keys()))
    return updates, errors


def _source_path_for_ref(ref: str, source_root: Path) -> Path:
    if ref.startswith("quick_probe."):
        return source_root / "perception" / "quick_probe.py"
    if ref.startswith("catalog."):
        return source_root / "navigation" / "catalog.py"
    if ref.startswith("layout."):
        return source_root / "agent" / "layout.py"
    raise ValueError(f"无法识别的来源前缀：{ref}")


def _apply_regex_once(
    text: str,
    pattern: re.Pattern[str],
    replacement: Callable[[re.Match[str]], str],
    label: str,
) -> str:
    new_text: str
    count: int
    new_text, count = pattern.subn(replacement, text)
    if count != 1:
        raise ValueError(f"在正式代码中定位 {label} 失败（匹配 {count} 处，要求 1 处）")
    return new_text


def _display_path(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def _apply_source_updates(
    index: SourceIndex,
    region_updates: Mapping[str, tuple[int, int, int, int]],
    point_updates: Mapping[str, tuple[int, int]],
    notches_updates: Mapping[str, int],
    source_root: Path,
) -> list[str]:
    file_texts: dict[Path, str] = {}
    summary: list[str] = []

    def get_text(path: Path) -> str:
        current: str | None = file_texts.get(path)
        if current is None:
            current = path.read_text(encoding="utf-8")
            file_texts[path] = current
        return current

    for ref, coords in region_updates.items():
        old_region: OcrRegion | None = index.region_by_ref.get(ref)
        if old_region is None:
            raise ValueError(f"判定区域来源不存在：{ref}")
        old_coords: tuple[int, int, int, int] = (
            old_region.x0,
            old_region.y0,
            old_region.x1,
            old_region.y1,
        )
        if old_coords == coords:
            continue
        if not (ref.startswith("quick_probe.") or ref.startswith("catalog.")):
            raise ValueError(f"判定区域来源前缀不支持：{ref}")
        name: str = ref.split(".", 1)[1]
        path: Path = _source_path_for_ref(ref, source_root)
        text: str = get_text(path)
        pattern: re.Pattern[str] = re.compile(
            rf"^({re.escape(name)}:\s*OcrRegion\s*=\s*OcrRegion\()"
            rf"\s*-?\d+\s*,\s*-?\d+\s*,\s*-?\d+\s*,\s*-?\d+(\s*\))",
            re.MULTILINE,
        )
        new_text: str = _apply_regex_once(
            text,
            pattern,
            lambda match, c=coords: (
                f"{match.group(1)}{c[0]}, {c[1]}, {c[2]}, {c[3]}{match.group(2)}"
            ),
            ref,
        )
        file_texts[path] = new_text
        summary.append(
            f"{ref}: {old_coords} -> {tuple(coords)}  [{_display_path(path)}]"
        )

    for ref, point in point_updates.items():
        old_point: DesignPoint | None = index.point_by_ref.get(ref)
        if old_point is None:
            raise ValueError(f"动作点来源不存在：{ref}")
        old_xy: tuple[int, int] = (old_point.x, old_point.y)
        if old_xy == point:
            continue
        if not ref.startswith("layout."):
            raise ValueError(f"动作点来源前缀不支持：{ref}")
        path = _source_path_for_ref(ref, source_root)
        text = get_text(path)
        x, y = point
        key_expr: str | None = None
        name = ""
        if ref.startswith("layout.UiTarget."):
            key_expr = "UiTarget." + ref[len("layout.UiTarget."):]
        elif ref.startswith("layout.Venue."):
            key_expr = "Venue." + ref[len("layout.Venue."):]
        elif ref.startswith("layout.InstrumentGroup."):
            key_expr = "InstrumentGroup." + ref[len("layout.InstrumentGroup."):]
        else:
            name = ref[len("layout."):]
        if key_expr is not None:
            pattern = re.compile(
                rf"^(\s*{re.escape(key_expr)}:\s*DesignPoint\()\s*-?\d+\s*,\s*-?\d+(\s*\),)",
                re.MULTILINE,
            )
        else:
            pattern = re.compile(
                rf"^(\s*{re.escape(name)}:\s*DesignPoint\s*=\s*DesignPoint\()"
                rf"\s*-?\d+\s*,\s*-?\d+(\s*\))",
                re.MULTILINE,
            )
        new_text = _apply_regex_once(
            text,
            pattern,
            lambda match, p=point: (
                f"{match.group(1)}{p[0]}, {p[1]}{match.group(2)}"
            ),
            ref,
        )
        file_texts[path] = new_text
        summary.append(f"{ref}: {old_xy} -> {point}  [{_display_path(path)}]")

    for ref, notches in notches_updates.items():
        old_value: int | None = index.int_by_ref.get(ref)
        if old_value is None:
            raise ValueError(f"整数来源不存在：{ref}")
        if old_value == notches:
            continue
        if not ref.startswith("layout."):
            raise ValueError(f"整数来源前缀不支持：{ref}")
        name = ref[len("layout."):]
        path = _source_path_for_ref(ref, source_root)
        text = get_text(path)
        pattern = re.compile(
            rf"^(\s*{re.escape(name)}:\s*int\s*=\s*)-?\d+(\s*(?:#.*)?)$",
            re.MULTILINE,
        )
        new_text = _apply_regex_once(
            text,
            pattern,
            lambda match, n=notches: f"{match.group(1)}{n}{match.group(2)}",
            ref,
        )
        file_texts[path] = new_text
        summary.append(
            f"{ref}: {old_value} -> {notches}  [{_display_path(path)}]"
        )

    if not summary:
        return summary

    for path, text in file_texts.items():
        ast.parse(text, filename=str(path))
    for path, text in file_texts.items():
        tmp_path: Path = path.with_name(path.name + ".tmp")
        tmp_path.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp_path, path)
    return summary


def _sync_tune_files(
    tune_root: Path,
    region_updates: Mapping[str, tuple[int, int, int, int]],
    point_updates: Mapping[str, tuple[int, int]],
    notches_updates: Mapping[str, int],
) -> tuple[int, list[str]]:
    changed_files: int = 0
    warnings: list[str] = []
    anchor_paths: list[Path] = sorted(tune_root.glob("*/anchors.json"))
    for path in anchor_paths:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            warnings.append(f"同步跳过 {path}：{exc}")
            continue
        if not isinstance(raw, dict):
            warnings.append(f"同步跳过 {path}：根节点不是对象")
            continue
        raw_items = raw.get("items")
        if not isinstance(raw_items, list):
            warnings.append(f"同步跳过 {path}：items 不是数组")
            continue
        changed: bool = False
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            ref = item.get("source_ref")
            if not isinstance(ref, str) or ref not in region_updates:
                continue
            x0, y0, x1, y1 = region_updates[ref]
            if (item.get("x0"), item.get("y0"), item.get("x1"), item.get("y1")) != (
                x0,
                y0,
                x1,
                y1,
            ):
                item["x0"] = x0
                item["y0"] = y0
                item["x1"] = x1
                item["y1"] = y1
                changed = True
        if changed:
            path.write_text(
                json.dumps(raw, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            changed_files += 1

    action_paths: list[Path] = sorted(tune_root.glob("*/actions.json"))
    for path in action_paths:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            warnings.append(f"同步跳过 {path}：{exc}")
            continue
        if not isinstance(raw, dict):
            warnings.append(f"同步跳过 {path}：根节点不是对象")
            continue
        raw_items = raw.get("items")
        if not isinstance(raw_items, list):
            warnings.append(f"同步跳过 {path}：items 不是数组")
            continue
        changed = False
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            ref = item.get("source_ref")
            if isinstance(ref, str) and ref in point_updates:
                x, y = point_updates[ref]
                if (item.get("x"), item.get("y")) != (x, y):
                    item["x"] = x
                    item["y"] = y
                    changed = True
            nref = item.get("notches_source_ref")
            if (
                item.get("point_kind") == PointKind.SCROLL.value
                and isinstance(nref, str)
                and nref in notches_updates
            ):
                notches = notches_updates[nref]
                if item.get("notches") != notches:
                    item["notches"] = notches
                    changed = True
        if changed:
            path.write_text(
                json.dumps(raw, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            changed_files += 1
    return changed_files, warnings


def _run_apply(
    target_dir: Path,
    targets: Sequence[tuple[int, PageId]],
    explicit_only: bool,
    index: SourceIndex,
) -> int:
    tune_root: Path = target_dir / "mark" / TUNE_DIR_NAME
    if not tune_root.is_dir():
        print(f"未找到微调目录：{tune_root}；请先运行本脚本生成微调数据。")
        return 1
    region_entries: dict[str, list[tuple[int, tuple[int, int, int, int]]]] = {}
    point_entries: dict[str, list[tuple[int, tuple[int, int]]]] = {}
    notches_entries: dict[str, list[tuple[int, int]]] = {}
    errors: list[str] = []
    loaded_pages: int = 0

    for number, page_id in targets:
        spec: PageSpec = PAGE_GRAPH.pages[page_id]
        page_dir: Path = tune_root / str(number)
        anchor_path: Path = page_dir / "anchors.json"
        action_path: Path = page_dir / "actions.json"
        has_anchor: bool = anchor_path.is_file()
        has_action: bool = action_path.is_file()
        if not has_anchor and not has_action:
            if explicit_only:
                errors.append(
                    f"界面 {number}.png ({page_id.value}) 缺少微调文件：{page_dir}"
                )
            continue
        loaded_pages += 1
        if has_anchor:
            try:
                anchor_file: TuneAnchorFile = _load_anchor_file(
                    anchor_path, spec, number, index
                )
            except ValueError as exc:
                errors.append(str(exc))
            else:
                for item in anchor_file.items:
                    bucket_a: list[tuple[int, tuple[int, int, int, int]]] | None = (
                        region_entries.get(item.source_ref)
                    )
                    if bucket_a is None:
                        region_entries[item.source_ref] = [
                            (number, (item.x0, item.y0, item.x1, item.y1))
                        ]
                    else:
                        bucket_a.append((number, (item.x0, item.y0, item.x1, item.y1)))
        if has_action:
            try:
                action_file: TuneActionFile = _load_action_file(
                    action_path, spec, number, index
                )
            except ValueError as exc:
                errors.append(str(exc))
            else:
                for item in action_file.items:
                    bucket_p: list[tuple[int, tuple[int, int]]] | None = (
                        point_entries.get(item.source_ref)
                    )
                    if bucket_p is None:
                        point_entries[item.source_ref] = [(number, (item.x, item.y))]
                    else:
                        bucket_p.append((number, (item.x, item.y)))
                    if item.point_kind == PointKind.SCROLL.value:
                        bucket_n: list[tuple[int, int]] | None = notches_entries.get(
                            item.notches_source_ref
                        )
                        if bucket_n is None:
                            notches_entries[item.notches_source_ref] = [
                                (number, item.notches)
                            ]
                        else:
                            bucket_n.append((number, item.notches))

    if errors:
        print("应用前检查失败，未修改正式代码：")
        for message in errors:
            print(f"  - {message}")
        return 1
    if loaded_pages == 0:
        print(f"未找到任何微调文件：{tune_root}/<编号>/(anchors.json|actions.json)")
        return 1

    region_current: dict[str, tuple[int, int, int, int]] = {
        ref: (region.x0, region.y0, region.x1, region.y1)
        for ref, region in index.region_by_ref.items()
    }
    point_current: dict[str, tuple[int, int]] = {
        ref: (point.x, point.y) for ref, point in index.point_by_ref.items()
    }
    region_updates, region_errors = _resolve_updates(
        region_current, region_entries, "判定区域"
    )
    point_updates, point_errors = _resolve_updates(
        point_current, point_entries, "动作点"
    )
    notches_updates, notches_errors = _resolve_updates(
        dict(index.int_by_ref), notches_entries, "滚轮格数"
    )
    all_errors: list[str] = region_errors + point_errors + notches_errors
    if all_errors:
        print("发现共享来源冲突，未修改正式代码：")
        for message in all_errors:
            print(f"  - {message}")
        print("请把引用同一 source_ref 的所有 tune 文件改成相同的新值后重试。")
        return 1
    if not region_updates and not point_updates and not notches_updates:
        print("没有发现相对正式代码的坐标修改；无需应用。")
        return 0

    try:
        summary: list[str] = _apply_source_updates(
            index,
            region_updates,
            point_updates,
            notches_updates,
            SRC_PACKAGE_DIR,
        )
    except (ValueError, OSError) as exc:
        print(f"应用失败，未修改正式代码：{exc}")
        return 1

    print(f"已应用 {len(summary)} 项坐标到正式代码：")
    for line in summary:
        print(f"  - {line}")
    synced, warnings = _sync_tune_files(
        tune_root, region_updates, point_updates, notches_updates
    )
    print(f"已同步 {synced} 个微调文件中引用同一 source_ref 的坐标。")
    for warning in warnings:
        print(f"  ! {warning}")
    print("建议用 git diff 检查正式代码改动，并重新运行脚本复核标记图。")
    return 0


def _parse_page_numbers(text: str) -> list[int]:
    result: list[int] = []
    for token in text.split(","):
        stripped: str = token.strip()
        if not stripped:
            raise ValueError(f"编号不能为空：{text!r}")
        try:
            number: int = int(stripped)
        except ValueError:
            raise ValueError(f"编号必须是 1..30 的整数：{stripped!r}") from None
        if not 1 <= number <= len(PAGE_ORDER):
            raise ValueError(f"编号超出范围 1..{len(PAGE_ORDER)}：{number}")
        result.append(number)
    return result


def _parse_args(argv: Sequence[str]) -> CliOptions:
    target_text: str | None = None
    font_text: str | None = None
    list_order: bool = False
    show_help: bool = False
    full_requested: bool = False
    only_numbers: list[int] = []
    apply_requested: bool = False
    reset_tune: bool = False
    index: int = 0
    while index < len(argv):
        argument: str = argv[index]
        if argument in ("-h", "--help"):
            show_help = True
        elif argument == "--list-order":
            list_order = True
        elif argument == "--apply":
            apply_requested = True
        elif argument == "--reset-tune":
            reset_tune = True
        elif argument in ("--full", "--all"):
            full_requested = True
        elif argument in ("--only", "--single", "--page"):
            if index + 1 >= len(argv):
                raise ValueError(f"{argument} 后需要页面编号（1..{len(PAGE_ORDER)}）")
            index += 1
            for number in _parse_page_numbers(argv[index]):
                if number not in only_numbers:
                    only_numbers.append(number)
        elif argument.startswith("--only=") or argument.startswith("--single="):
            value: str = argument.split("=", 1)[1]
            for number in _parse_page_numbers(value):
                if number not in only_numbers:
                    only_numbers.append(number)
        elif argument == "--font":
            if index + 1 >= len(argv):
                raise ValueError("--font 后需要字体文件路径")
            index += 1
            font_text = argv[index]
        elif argument.startswith("--font="):
            font_text = argument.split("=", 1)[1]
        elif argument.startswith("-"):
            raise ValueError(f"未知参数：{argument}")
        else:
            if target_text is not None:
                raise ValueError("只能指定一个截图目录")
            target_text = argument
        index += 1
    if full_requested and only_numbers:
        raise ValueError("--full/--all 不能与 --single/--only 同时使用")
    if apply_requested and reset_tune:
        raise ValueError("--apply 不能与 --reset-tune 同时使用")
    if show_help:
        return CliOptions(None, None, False, True, (), False, False)
    target_dir: Path | None = None if target_text is None else Path(target_text)
    font_path: Path | None = None if font_text is None else Path(font_text)
    return CliOptions(
        target_dir,
        font_path,
        list_order,
        False,
        tuple(only_numbers),
        apply_requested,
        reset_tune,
    )


def main(argv: Sequence[str] | None = None) -> int:
    arguments: Sequence[str] = sys.argv[1:] if argv is None else argv
    try:
        options: CliOptions = _parse_args(arguments)
    except ValueError as exc:
        print(f"参数错误：{exc}")
        print(USAGE)
        return 2
    if options.show_help:
        print(USAGE)
        return 0
    try:
        _validate_page_order()
    except RuntimeError as exc:
        print(f"页面顺序校验失败：{exc}")
        return 1
    if options.list_order or options.target_dir is None:
        print(_format_order_text())
        if options.target_dir is None:
            return 0

    target_dir: Path = options.target_dir
    if not target_dir.is_dir():
        print(f"截图目录不存在：{target_dir}")
        return 2
    try:
        source_index: SourceIndex = _build_source_index()
    except RuntimeError as exc:
        print(f"正式代码坐标来源检查失败：{exc}")
        return 1

    selected_set: set[int]
    if options.only_pages:
        selected_set = set(options.only_pages)
        mode_label: str = "单测" if len(selected_set) == 1 else "选测"
    else:
        selected_set = set(range(1, len(PAGE_ORDER) + 1))
        mode_label = "全测"
    targets: list[tuple[int, PageId]] = [
        (number, page_id)
        for number, page_id in enumerate(PAGE_ORDER, start=1)
        if number in selected_set
    ]
    total_targets: int = len(targets)
    index_width: int = len(str(total_targets))

    if options.apply:
        return _run_apply(
            target_dir,
            targets,
            explicit_only=bool(options.only_pages),
            index=source_index,
        )

    try:
        font_path: Path = _resolve_font_path(options.font_path)
    except ValueError as exc:
        print(str(exc))
        return 2

    try:
        font_label: ImageFont.FreeTypeFont = _load_font(font_path, 17)
        font_header: ImageFont.FreeTypeFont = _load_font(font_path, 20)
        font_notes: ImageFont.FreeTypeFont = _load_font(font_path, 16)
    except ValueError as exc:
        print(str(exc))
        return 2

    output_dir: Path = target_dir / "mark"
    output_dir.mkdir(parents=True, exist_ok=True)
    _write_order_file(output_dir)
    tune_root: Path = output_dir / TUNE_DIR_NAME
    _ensure_tune_readme(tune_root)

    errors: list[str] = []
    missing: list[str] = []
    processed: int = 0
    for display_index, (number, page_id) in enumerate(targets, start=1):
        input_path: Path = target_dir / f"{number}.png"
        output_path: Path = output_dir / f"{number}-mark.png"
        if not input_path.is_file():
            missing.append(input_path.name)
            errors.append(f"缺少 {input_path.name}")
            continue
        try:
            with Image.open(input_path) as opened:
                image_width: int = int(opened.width)
                image_height: int = int(opened.height)
                if image_width != DESIGN_WIDTH or image_height != DESIGN_HEIGHT:
                    errors.append(
                        f"{input_path.name} 尺寸为 {image_width}×{image_height}，"
                        f"要求 {DESIGN_WIDTH}×{DESIGN_HEIGHT}"
                    )
                    continue
                source: Image.Image = opened.convert("RGB")
        except OSError as exc:
            errors.append(f"读取 {input_path.name} 失败：{exc}")
            continue

        spec: PageSpec = PAGE_GRAPH.pages[page_id]
        code_marks: PageMarks = _collect_page_marks(spec, source_index)
        tune_files: TunePageFiles
        try:
            tune_files = _ensure_tune_page(
                tune_root,
                number,
                spec,
                code_marks,
                source_index,
                options.reset_tune,
            )
        except (ValueError, OSError) as exc:
            errors.append(f"{number}.png 微调数据错误：{exc}")
            continue
        marks: PageMarks = _marks_from_tune(
            code_marks, tune_files.anchor_file, tune_files.action_file
        )
        created_tune: bool = tune_files.created_anchor or tune_files.created_action
        data_label: str = f"mark/tune/{number}/anchors.json + actions.json"
        if created_tune:
            data_label += "（已按正式代码导出）"
        result: Image.Image = _render_marked_image(
            source,
            number,
            spec,
            marks,
            data_label,
            font_label,
            font_header,
            font_notes,
        )
        result.save(output_path, format="PNG")
        processed += 1
        click_count: int = sum(
            1 for group in _group_point_marks(marks.points)
            if group[0].kind is PointKind.CLICK
        )
        scroll_count: int = len(_group_point_marks(marks.points)) - click_count
        region_count: int = len(_group_region_marks(marks.regions))
        tune_state: str = "已导出" if created_tune else "已读取"
        print(
            f"[{mode_label} {display_index:0{index_width}d}/{total_targets}] "
            f"{input_path.name} "
            f"({page_id.value}) -> {output_path.name}  "
            f"tune={tune_state} "
            f"判定/排除框={region_count} 点击点={click_count} 滚轮点={scroll_count} "
            f"其他说明={len(marks.notes)}"
        )

    print(f"\n完成（{mode_label}）：处理 {processed}/{total_targets} 张，输出目录：{output_dir}")
    if missing:
        print("缺少截图：" + ", ".join(missing))
    if errors:
        print("存在问题：")
        for message in errors:
            print(f"  - {message}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
