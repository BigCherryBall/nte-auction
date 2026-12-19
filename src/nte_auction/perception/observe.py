"""只读“观察模式”：读屏 / OCR / 网格回放，并记录结果；绝不发送任何输入。

用法（PowerShell，工作目录为仓库根）::

    $env:PYTHONPATH='src'
    python -m nte_auction.perception.observe --image tests/fixtures/new_shot/拍卖主界面.png
    python -m nte_auction.perception.observe --live --record-dir data/p3_live
    python -m nte_auction.perception.observe --grid 网格-顶.png 网格-中.png 网格-底.png
    python -m nte_auction.perception.observe --grid ... --replay-models

安全边界：
- ``--live`` 只调用 ``find_game_window`` 与 ``capture_client``；后者默认要求游戏窗口
  在前台且未最小化，否则在抓屏前拒绝；
- 本模块不导入任何 ``agent``/键鼠输入代码，也不会滚动、点击、切前台；
- 网格回放要求调用方已经分别取得顶/中/底三张**同一回合**的 1920×1080 客户区图；
  它不指挥滚动，也不从截图之外猜测缺失行。
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from pathlib import Path

from PIL import Image
from PIL import ImageChops, ImageStat

from nte_auction.domain.enums import PageKind
from nte_auction.domain.observations import PageObservation
from nte_auction.models.bidding import BiddingModelOutput, BudgetRule
from nte_auction.models.contracts import FieldBuff
from nte_auction.models.valuation.contracts import EstimationModelOutput

from .capture import CaptureOutcome, capture_client, find_game_window
from .frame import (
    Frame,
    FrameCoordinateError,
    FrameQuality,
    FrameSource,
    PixelRect,
    normalize_frame,
)
from .grid import (
    DEFAULT_GRID,
    GridCaptureResult,
    GridGeometry,
    merge_grid_pages,
)
from .hud import (
    ReadOnlyInterpreter,
    ScreenRead,
    SettlementHudObservation,
    SetupHudObservation,
    ReportHudObservation,
)
from .observations import RoundHudObservation
from .window import LocatedWindow

__all__: list[str] = [
    "FrameObservation",
    "ObservedCapture",
    "infer_content_rect",
    "parse_content_rect",
    "load_observation_frame",
    "observe_frame",
    "observe_image",
    "observe_live",
    "merge_observed_grid",
    "describe_screen",
    "describe_grid",
    "main",
]

_LIVE_STABILITY_INTERVAL_SECONDS: float = 0.15
_LIVE_STABILITY_MEAN_ABS_DIFF: float = 0.75


# ── 观察结果与加载 ────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class FrameObservation:
    """一帧 + 一次只读屏幕解释（包含页面、HUD、OCR token 与问题列表）。"""

    frame: Frame
    read: ScreenRead

    def page_observation(self) -> PageObservation:
        """转成中枢使用的页面质量观测（质量位完全来自帧）。"""
        quality: FrameQuality = self.frame.quality
        return PageObservation(
            page=self.read.page.page,
            round_no=self.read.page.round_no,
            stable=quality.stable,
            foreground=quality.foreground,
            window_ok=quality.window_ok,
        )


@dataclass(frozen=True, slots=True)
class ObservedCapture:
    """一次只读实机抓屏尝试 + 成功时的屏幕解释。"""

    capture: CaptureOutcome
    observation: FrameObservation | None


def infer_content_rect(image: Image.Image) -> PixelRect:
    """推断常见截图的客户区位置。

    - 当前版本 QQ 窗口截图 ``1922×1112``：边框 1px、标题栏 31px → ``(1,31,1920,1080)``；
    - 16:9 的无标题栏/全屏截图 → 整张图即内容区；
    - 其它尺寸必须显式提供 ``--content-rect X,Y,W,H``，不猜。
    """
    width, height = image.size
    if width == 1922 and height == 1112:
        return PixelRect(1, 31, 1920, 1080)
    if width == 1920 and height == 1080:
        return PixelRect(0, 0, 1920, 1080)
    if abs(width / height - 16.0 / 9.0) < 0.002:
        return PixelRect(0, 0, width, height)
    raise ValueError(
        f"无法自动判断 {width}×{height} 的客户区；请显式传 --content-rect X,Y,W,H"
    )


def parse_content_rect(text: str) -> PixelRect:
    """解析命令行 ``X,Y,W,H``（客户区左上角 x/y + 宽高，半开语义）。"""
    parts: list[str] = [part.strip() for part in text.replace("，", ",").split(",")]
    if len(parts) != 4:
        raise ValueError("content-rect 必须形如 X,Y,W,H（四个整数）")
    try:
        values: list[int] = [int(part) for part in parts]
    except ValueError as exc:
        raise ValueError(f"content-rect 必须全为整数：{text!r}") from exc
    return PixelRect(x=values[0], y=values[1], width=values[2], height=values[3])


def load_observation_frame(
    path: Path,
    *,
    content_rect: PixelRect | None = None,
    frame_id: int = 0,
    batch_id: int = 0,
    captured_at: datetime | None = None,
) -> Frame:
    """从离线截图文件加载并归一化一帧（只读，不下载、不输入）。"""
    if not isinstance(path, Path):
        raise ValueError("path 必须是 Path")
    with Image.open(path) as source:
        source.load()
        rgb: Image.Image = source.convert("RGB")
    rect: PixelRect = (
        content_rect if content_rect is not None else infer_content_rect(rgb)
    )
    return normalize_frame(
        rgb,
        rect,
        frame_id=frame_id,
        batch_id=batch_id,
        captured_at=captured_at,
        quality=FrameQuality(
            window_ok=True,
            foreground=True,
            stable=True,
            source=FrameSource.FILE,
            notes=("offline screenshot",),
        ),
    )


def observe_frame(
    frame: Frame,
    interpreter: ReadOnlyInterpreter,
) -> FrameObservation:
    """解释一帧已归一化画面；不读磁盘、不抓屏、不输入。"""
    if not isinstance(frame, Frame):
        raise ValueError("frame 必须是 Frame")
    if not isinstance(interpreter, ReadOnlyInterpreter):
        raise ValueError("interpreter 必须是 ReadOnlyInterpreter")
    read: ScreenRead = interpreter.interpret(frame.image)
    return FrameObservation(frame=frame, read=read)


def observe_image(
    path: Path,
    interpreter: ReadOnlyInterpreter | None = None,
    *,
    content_rect: PixelRect | None = None,
    frame_id: int = 0,
    batch_id: int = 0,
) -> FrameObservation:
    """离线截图 → Frame → 页面/HUD 解释（只读回放入口）。"""
    effective_interpreter: ReadOnlyInterpreter = (
        interpreter if interpreter is not None else ReadOnlyInterpreter()
    )
    frame: Frame = load_observation_frame(
        path,
        content_rect=content_rect,
        frame_id=frame_id,
        batch_id=batch_id,
    )
    return observe_frame(frame, effective_interpreter)


def observe_live(
    interpreter: ReadOnlyInterpreter | None = None,
    *,
    frame_id: int = 0,
    batch_id: int = 0,
    require_foreground: bool = True,
) -> ObservedCapture:
    """实机只读：定位游戏窗口 → 连续抓两次客户区确认稳定 → 解释；绝不输入。

    单次截图默认 `stable=False`；只有两次抓屏（间隔 0.15 秒）平均像素差
    ≤0.75/255 时才把最终帧标为 `stable=True`；计数秒数的小变化通常低于阈值，
    而切页/大幅动画会超过阈值并保持 `stable=False`。无论稳定与否都如实返回，
    调用方/中枢可继续等待。
    """
    window: LocatedWindow | None = find_game_window()
    if window is None:
        return ObservedCapture(
            capture=CaptureOutcome.failure(
                "未找到异环游戏窗口（标题含“异环”或进程 HTGame.exe）；不能抓屏"
            ),
            observation=None,
        )
    outcome: CaptureOutcome = capture_client(
        window,
        frame_id=frame_id,
        batch_id=batch_id,
        require_foreground=require_foreground,
    )
    if not outcome.ok or outcome.frame is None:
        return ObservedCapture(capture=outcome, observation=None)
    time.sleep(_LIVE_STABILITY_INTERVAL_SECONDS)
    second: CaptureOutcome = capture_client(
        window,
        frame_id=frame_id,
        batch_id=batch_id,
        require_foreground=require_foreground,
    )
    if not second.ok or second.frame is None:
        return ObservedCapture(capture=second, observation=None)
    stable: bool = (
        _mean_abs_difference(outcome.frame.image, second.frame.image)
        <= _LIVE_STABILITY_MEAN_ABS_DIFF
    )
    stable_notes: tuple[str, ...] = (
        ()
        if stable
        else ("两次抓屏画面差异超过阈值，stable=False",)
    )
    stable_quality: FrameQuality = replace(
        second.frame.quality, stable=stable, notes=stable_notes
    )
    stable_frame: Frame = replace(second.frame, quality=stable_quality)
    stable_outcome: CaptureOutcome = CaptureOutcome.success(
        stable_frame, window=second.window
    )
    effective_interpreter: ReadOnlyInterpreter = (
        interpreter if interpreter is not None else ReadOnlyInterpreter()
    )
    observation: FrameObservation = observe_frame(stable_frame, effective_interpreter)
    return ObservedCapture(capture=stable_outcome, observation=observation)


def _mean_abs_difference(first: Image.Image, second: Image.Image) -> float:
    """两帧逐通道平均绝对像素差（0..255）；尺寸不一致返回 255。"""
    if first.size != second.size or first.mode != second.mode:
        return 255.0
    difference: Image.Image = ImageChops.difference(first, second)
    means: list[float] = ImageStat.Stat(difference).mean
    if not means:
        return 255.0
    return sum(means) / len(means)


def merge_observed_grid(
    frames: Sequence[Frame],
    *,
    system_estimate: int,
    buff: FieldBuff | None,
    round_no: int,
    layout: GridGeometry = DEFAULT_GRID,
) -> GridCaptureResult:
    """三张顶/中/底帧 → 对齐整仓 → 校验/对账结果。

    要求三帧来自同一 batch、质量位可信（前台/窗口/稳定均通过）；回合/页面号无法
    仅从 Frame 证明，CLI 的 ``--grid`` 会逐页 OCR 校验，库调用方须保证同回合。
    """
    if len(frames) != 3:
        raise ValueError("完整网格采集必须恰好 3 帧：顶 / 中 / 底")
    page_images: list[Image.Image] = []
    frame_ids: list[int] = []
    batch_ids: set[int] = set()
    sources: set[FrameSource] = set()
    for frame in frames:
        if not isinstance(frame, Frame):
            raise ValueError("frames 元素必须是 Frame")
        if not frame.quality.is_trustworthy:
            raise ValueError(
                "网格帧质量不可信（需 window_ok/foreground/stable 均为 True）；"
                f"frame_id={frame.frame_id}, quality={frame.quality!r}"
            )
        page_images.append(frame.image)
        frame_ids.append(frame.frame_id)
        batch_ids.add(frame.batch_id)
        sources.add(frame.quality.source)
    if len(batch_ids) != 1:
        raise ValueError(
            "三张网格帧必须来自同一批采集（batch_id 相同）；实际 "
            f"{sorted(batch_ids)}，拒绝拼装不同批次的画面"
        )
    if len(sources) != 1:
        raise ValueError(
            f"三张网格帧来源不一致：{[source.value for source in sources]}；拒绝混合实机与回放"
        )
    return merge_grid_pages(
        page_images,
        system_estimate=system_estimate,
        buff=buff,
        layout=layout,
        frame_ids=frame_ids,
        round_no=round_no,
    )


# ── 人类可读报告 ──────────────────────────────────────────────────────────────


def _enum_value(value: Enum | None) -> str:
    if value is None:
        return "None"
    return str(value.value)


def _quality_text(frame: Frame) -> str:
    quality: FrameQuality = frame.quality
    flags: list[str] = []
    if quality.window_ok:
        flags.append("window_ok")
    if quality.foreground:
        flags.append("foreground")
    if quality.stable:
        flags.append("stable")
    notes: str = (" notes=[" + "；".join(quality.notes) + "]") if quality.notes else ""
    return f"source={quality.source.value} flags=[{','.join(flags) or '-'}]{notes}"


def describe_screen(observation: FrameObservation) -> str:
    """把一次屏幕观察格式化成可保存的纯文本（不依赖终端颜色/第三方库）。"""
    frame: Frame = observation.frame
    read: ScreenRead = observation.read
    lines: list[str] = [
        f"frame_id={frame.frame_id} batch_id={frame.batch_id} "
        f"captured_at={frame.captured_at.isoformat()}",
        f"normalized={frame.image.width}x{frame.image.height} "
        f"source={frame.transform.source_size.width}x{frame.transform.source_size.height} "
        f"scale={frame.transform.scale:.5f}",
        f"quality: {_quality_text(frame)}",
        f"page={read.page.page.value} round_no={read.page.round_no} "
        f"confidence={read.page.confidence:.2f} signals={','.join(read.page.signals)}",
    ]
    round_hud: RoundHudObservation | None = read.round_hud
    if round_hud is not None:
        lines.extend(
            [
                f"mode={round_hud.display_mode.value} overlay={round_hud.overlay.value} "
                f"history_complete={round_hud.history_complete}",
                f"buff={_enum_value(round_hud.buff)} box={_enum_value(round_hud.box)} "
                f"venue={_enum_value(round_hud.venue)} assistant={round_hud.assistant.value}",
                f"system_estimate={round_hud.system_estimate} assets={round_hud.assets} "
                f"countdown_seconds={round_hud.countdown_seconds}",
                "players:",
            ]
        )
        for index, player in enumerate(round_hud.players, start=1):
            lines.append(
                f"  {index}. {player.name!r} myself={player.is_myself} "
                f"exited={player.has_exited} history={list(player.bidding_history)}"
            )
        lines.append(f"infos({len(round_hud.infos)}):")
        for info in round_hud.infos:
            lines.append(f"  - {info!r}")
        if round_hud.revealed_bids and any(
            bid is not None for bid in round_hud.revealed_bids
        ):
            lines.append("revealed_bids:")
            for index, bid in enumerate(round_hud.revealed_bids, start=1):
                if bid is not None:
                    lines.append(f"  {index}. {bid.text} (kind={bid.kind.value})")
    setup_hud: SetupHudObservation | None = read.setup_hud
    if setup_hud is not None:
        lines.extend(
            [
                f"overlay={setup_hud.overlay.value} venue={_enum_value(setup_hud.venue)} "
                f"assistant={setup_hud.assistant.value} "
                f"instrument_group={_enum_value(setup_hud.instrument_group)} "
                f"assets={setup_hud.assets}",
            ]
        )
    settlement_hud: SettlementHudObservation | None = read.settlement_hud
    if settlement_hud is not None:
        lines.extend(
            [
                f"winner={settlement_hud.winner_name!r} deal={settlement_hud.deal_price} "
                f"actual={settlement_hud.actual_value} profit={settlement_hud.profit_loss} "
                f"bonus={settlement_hud.bonus} estimate={settlement_hud.system_estimate} "
                f"assets={settlement_hud.assets} assistant={settlement_hud.assistant.value}",
            ]
        )
    report_hud: ReportHudObservation | None = read.report_hud
    if report_hud is not None:
        lines.append(f"report_rows({len(report_hud.rows)}):")
        for index, row in enumerate(report_hud.rows, start=1):
            lines.append(
                f"  {index}. name={row.name!r} uid={row.uid} level={row.level} "
                f"level_read_ok={row.level_read_ok}"
            )
    if read.issues:
        lines.append("issues:")
        for issue in read.issues:
            lines.append(f"  - {issue}")
    else:
        lines.append("issues: none")
    return "\n".join(lines)


def describe_grid(result: GridCaptureResult) -> str:
    """把一次网格采集结果格式化成可保存的纯文本。"""
    lines: list[str] = [
        f"grid: round_no={result.round_no} system_estimate={result.system_estimate} "
        f"buff={_enum_value(result.buff)}",
        f"complete={result.complete} verified={result.verified} "
        f"items={len(result.items)}",
        f"reconciliation: status={result.reconciliation.status.value} "
        f"lower_bound={result.reconciliation.lower_bound} "
        f"delta={result.reconciliation.delta}",
        f"  detail: {result.reconciliation.detail}",
        f"  known_value={result.reconciliation.known_value} "
        f"unknown_value={result.reconciliation.unknown_value} "
        f"counted_items={result.reconciliation.counted_items} "
        f"uncounted_items={result.reconciliation.uncounted_items}",
    ]
    lines.append("pages:")
    for page in result.pages:
        lines.append(
            f"  {page.page_index}. role={page.role.value} valid={page.valid} "
            f"frame_id={page.frame_id if page.has_frame_id else '-'} "
            f"offset_px={page.abs_offset_px:.1f} start_row={page.abs_start_row:.2f} "
            f"visible_rows={list(page.fully_visible_rows)} "
            f"sampled_rows={list(page.sampled_rows)}"
        )
    if result.issues:
        lines.append("issues:")
        for issue in result.issues:
            lines.append(f"  - {issue}")
    else:
        lines.append("issues: none")
    lines.append(f"items({len(result.items)}):")
    for item in result.items:
        if item.pos is not None:
            location: str = f"pos=({item.pos.row},{item.pos.col})"
        elif item.display is not None:
            location = f"display=({item.display.row},{item.display.col})"
        else:
            location = "loc=?"
        shape_text: str = "-"
        if item.shape is not None:
            shape_text = f"{item.shape.rows}x{item.shape.cols}"
        lines.append(
            f"  {location} shape={shape_text} item_id={item.item_id} "
            f"value={item.value} quality={item.quality.value} type={item.item_type.value}"
        )
    return "\n".join(lines)


# ── 命令行 ────────────────────────────────────────────────────────────────────


def _build_parser() -> argparse.ArgumentParser:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        prog="python -m nte_auction.perception.observe",
        description="P3 只读观察模式：读取截图/当前游戏窗口并记录；不点击、不滚动、不激活窗口。",
    )
    group: argparse._MutuallyExclusiveGroup = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--image", type=Path, help="离线截图路径（按客户区自动归一化 1920x1080）")
    group.add_argument("--live", action="store_true", help="只读抓取当前前台异环窗口一次")
    group.add_argument(
        "--grid",
        nargs=3,
        type=Path,
        metavar=("TOP", "MIDDLE", "BOTTOM"),
        help="同一回合的三张 1920x1080 客户区截图：顶 / 中 / 底（离线网格回放）",
    )
    parser.add_argument(
        "--content-rect",
        metavar="X,Y,W,H",
        help="覆盖自动客户区判断（例如 QQ 截图 1922x1112 自动用 1,31,1920,1080）",
    )
    parser.add_argument(
        "--record-dir",
        type=Path,
        help="保存记录（归一化 PNG + report.txt）的目录",
    )
    parser.add_argument(
        "--replay-models",
        action="store_true",
        help="仅配合 --grid：把回合观测重放为真实估价/出价模型输入并运行模型",
    )
    return parser


def _write_record(
    record_dir: Path | None,
    *,
    report: str,
    frame: Frame | None = None,
    grid: GridCaptureResult | None = None,
    stem: str = "observation",
) -> None:
    if record_dir is None:
        return
    record_dir.mkdir(parents=True, exist_ok=True)
    report_path: Path = record_dir / f"{stem}_report.txt"
    report_path.write_text(report + "\n", encoding="utf-8")
    if frame is not None:
        frame.image.save(record_dir / f"{stem}_frame.png")
    if grid is not None and grid.canvas is not None:
        grid.canvas.save(record_dir / f"{stem}_grid_canvas.png")


def _run_replay_models(
    observation: FrameObservation,
    grid: GridCaptureResult,
) -> str:
    """把同一回合的屏幕读取 + 网格重放为模型输入并运行当前版本真实模型。"""
    from nte_auction.adapter.inputs import (
        build_bidding_input,
        build_estimation_input,
    )
    from nte_auction.adapter.perception import round_observation_from_read
    from nte_auction.domain.observations import RoundObservation
    from nte_auction.models.bidding import BiddingModelInput, BudgetRule
    from nte_auction.models.bidding.simple_linear import SimpleLinearBiddingModel
    from nte_auction.models.valuation.contracts import EstimationModelInput
    from nte_auction.models.valuation.single_cell_average import (
        SingleCellAverageModel,
    )

    round_observation: RoundObservation = round_observation_from_read(
        observation.read, grid
    )
    estimation_input: EstimationModelInput = build_estimation_input(round_observation)
    valuation_model: SingleCellAverageModel = SingleCellAverageModel()
    valuation_output: EstimationModelOutput = valuation_model.forward(estimation_input)
    budget_rule: BudgetRule = BudgetRule()
    bidding_input: BiddingModelInput = build_bidding_input(
        round_observation,
        valuation_output,
        budget_rule,
        round_observation.players,
    )
    bidding_model: SimpleLinearBiddingModel = SimpleLinearBiddingModel()
    bidding_output: BiddingModelOutput = bidding_model.forward(bidding_input)
    lines: list[str] = [
        "model replay:",
        f"  round_observation: round={round_observation.round_no} "
        f"items={len(round_observation.grid)} players={len(round_observation.players)} "
        f"infos={len(round_observation.infos)}",
        f"  estimation_input: grid={len(estimation_input.grid)} "
        f"round={estimation_input.round} buff={estimation_input.buff.value} "
        f"system_estimate={estimation_input.system_estimate}",
        f"  valuation_output: price_estimate={valuation_output.price_estimate} "
        f"mean={valuation_output.distribution.mean} "
        f"known={valuation_output.known_value} "
        f"unknown_expected={valuation_output.unknown_expected_value} "
        f"reliability={valuation_output.reliability.value}",
        f"  bidding_input: grid_total_estimate={bidding_input.grid_total_estimate} "
        f"round={bidding_input.round} factor={bidding_input.factor} "
        f"players={len(bidding_input.players)}",
        f"  bidding_output: bid_decision={bidding_output.bid_decision} "
        f"suggest_exit={bidding_output.suggest_exit} intent={bidding_output.intent.value} "
        f"reason={bidding_output.reason!r}",
    ]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """只读观察 CLI 主入口。"""
    parser: argparse.ArgumentParser = _build_parser()
    args: argparse.Namespace = parser.parse_args(list(argv) if argv is not None else None)
    content_rect: PixelRect | None = None
    if args.content_rect:
        try:
            content_rect = parse_content_rect(str(args.content_rect))
        except ValueError as exc:
            print(f"参数错误：{exc}", file=sys.stderr)
            return 2
    record_dir: Path | None = args.record_dir if isinstance(args.record_dir, Path) else None

    try:
        interpreter: ReadOnlyInterpreter = ReadOnlyInterpreter()
        if args.live:
            observed: ObservedCapture = observe_live(interpreter)
            if observed.observation is None:
                error: str = observed.capture.error or "实机抓屏失败"
                print(f"只读观察失败：{error}", file=sys.stderr)
                if observed.capture.window is not None:
                    window_info: LocatedWindow = observed.capture.window
                    print(
                        f"窗口：{window_info.title!r} client={window_info.client_rect.width}x"
                        f"{window_info.client_rect.height} foreground={window_info.foreground} "
                        f"minimized={window_info.minimized}",
                        file=sys.stderr,
                    )
                return 1
            report: str = describe_screen(observed.observation)
            print(report)
            _write_record(
                record_dir,
                report=report,
                frame=observed.observation.frame,
                stem="live",
            )
            return 0
        if args.image is not None:
            image_path: Path = args.image if isinstance(args.image, Path) else Path(str(args.image))
            observation: FrameObservation = observe_image(
                image_path,
                interpreter,
                content_rect=content_rect,
            )
            report = describe_screen(observation)
            print(report)
            _write_record(
                record_dir,
                report=report,
                frame=observation.frame,
                stem="observation",
            )
            return 0
        if args.grid:
            paths: list[Path] = [Path(str(item)) for item in args.grid]
            frames: list[Frame] = [
                load_observation_frame(path, content_rect=content_rect, frame_id=index)
                for index, path in enumerate(paths)
            ]
            grid_observations: list[FrameObservation] = [
                observe_frame(frame, interpreter) for frame in frames
            ]
            first_observation: FrameObservation = grid_observations[0]
            round_hud: RoundHudObservation | None = first_observation.read.round_hud
            if first_observation.read.page.page is not PageKind.AUCTION_ROUND or round_hud is None:
                print(
                    "无法回放网格：顶页不是可解析的 AUCTION_ROUND（缺少回合号/估价/buff）",
                    file=sys.stderr,
                )
                return 1
            page_mismatch: list[str] = []
            for page_index, page_observation in enumerate(grid_observations):
                if page_observation.read.page.page is not PageKind.AUCTION_ROUND:
                    page_mismatch.append(
                        f"第 {page_index + 1} 张页面是 {page_observation.read.page.page.value}"
                    )
                elif page_observation.read.page.round_no != round_hud.round_no:
                    page_mismatch.append(
                        f"第 {page_index + 1} 张是第 "
                        f"{page_observation.read.page.round_no} 回合"
                    )
            if page_mismatch:
                print(
                    "三张网格截图不是同一回合的 AUCTION_ROUND："
                    + "；".join(page_mismatch),
                    file=sys.stderr,
                )
                return 1
            result: GridCaptureResult = merge_observed_grid(
                frames,
                system_estimate=round_hud.system_estimate,
                buff=round_hud.buff,
                round_no=round_hud.round_no,
            )
            report = (
                describe_screen(first_observation)
                + "\n\n"
                + describe_grid(result)
            )
            if args.replay_models:
                try:
                    report += "\n\n" + _run_replay_models(first_observation, result)
                except Exception as exc:
                    print(
                        f"模型重放失败：{type(exc).__name__}: {exc}",
                        file=sys.stderr,
                    )
                    print(report)
                    _write_record(
                        record_dir,
                        report=report,
                        frame=first_observation.frame,
                        grid=result,
                        stem="grid",
                    )
                    return 1
            print(report)
            _write_record(
                record_dir,
                report=report,
                frame=first_observation.frame,
                grid=result,
                stem="grid",
            )
            return 0
    except (OSError, ValueError, FrameCoordinateError) as exc:
        print(f"只读观察失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
