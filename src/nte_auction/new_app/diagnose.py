"""new_app 阶段 3.1 只读页面观察诊断入口（绝不发送游戏输入）。

用途：在 Win10 实机单独验证 ``LiveNavigationVision`` 与
``PageNavigationInterpreter``，不接入旧神经中枢、不执行动作、不写动作账本。

用法（PowerShell，工作目录为仓库根）::

    $env:PYTHONPATH='src'
    python -m nte_auction.new_app.diagnose
    python -m nte_auction.new_app.diagnose --full
    python -m nte_auction.new_app.diagnose --wait-for auction_home --timeout 10

- 单帧模式：单次抓屏 → ``observe_local`` 局部锚点 rec-only；加 ``--full``
  额外调用 ``read_screen`` 做全图 OCR/解释并用 ``observe_full`` 兜底匹配；
- 等待模式：调用 ``PageNavigationInterpreter.wait_for``，正常阶段只做局部
  rec-only 轮询，超时后做一次全图 OCR 兜底；到达目标页返回 0，其它结果返回 1；
- 本阶段诊断入口不注册停止信号，使用 Ctrl+C 中断；不提供任何恢复动作。
"""

from __future__ import annotations

import argparse
import math
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass

from nte_auction.navigation import (
    DEFAULT_POLL_INTERVAL_SECONDS,
    NavigationClockPort,
    NavigationVisionPort,
    PageId,
    PageNavigationInterpreter,
    PageNetworkObserver,
    PageVisit,
    PageWaitResult,
)
from nte_auction.perception.capture import CaptureOutcome
from nte_auction.perception.frame import Frame, FrameQuality
from nte_auction.perception.hud import ScreenRead
from nte_auction.perception.window import LocatedWindow

from .vision import LiveNavigationVision


@dataclass(frozen=True, slots=True)
class SingleFrameDiagnostic:
    """一次单帧只读诊断的结果；失败时 ``error`` 给出中文原因。"""

    capture: CaptureOutcome
    local_visit: PageVisit | None = None
    screen: ScreenRead | None = None
    full_visit: PageVisit | None = None
    error: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.capture, CaptureOutcome):
            raise ValueError("SingleFrameDiagnostic.capture 必须是 CaptureOutcome")
        if self.local_visit is not None and not isinstance(self.local_visit, PageVisit):
            raise ValueError("SingleFrameDiagnostic.local_visit 必须是 PageVisit 或 None")
        if self.screen is not None and not isinstance(self.screen, ScreenRead):
            raise ValueError("SingleFrameDiagnostic.screen 必须是 ScreenRead 或 None")
        if self.full_visit is not None and not isinstance(self.full_visit, PageVisit):
            raise ValueError("SingleFrameDiagnostic.full_visit 必须是 PageVisit 或 None")
        if self.error is not None and (
            not isinstance(self.error, str) or not self.error.strip()
        ):
            raise ValueError("SingleFrameDiagnostic.error 必须是非空 str 或 None")


class _MonotonicClock:
    """诊断入口使用的最小单调时钟；不依赖旧 ``automation`` 包。"""

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        if seconds < 0.0:
            raise ValueError("sleep 秒数不能为负")
        time.sleep(seconds)


def observe_once(
    vision: NavigationVisionPort,
    *,
    observer: PageNetworkObserver | None = None,
    include_full: bool = False,
) -> SingleFrameDiagnostic:
    """单次抓屏做只读页面诊断。

    - 不等待整帧稳定，不做任何重试；
    - 默认只做局部锚点 rec-only；``include_full=True`` 时额外执行一次
      ``vision.read_screen(image)`` 与 ``observe_full(screen)``；
    - 抓屏失败、OCR 异常都写入返回结果，不向调用方抛出。
    """
    if not isinstance(vision, NavigationVisionPort):
        raise TypeError("vision 必须是 NavigationVisionPort")
    if not isinstance(include_full, bool):
        raise TypeError("include_full 必须是 bool")
    effective_observer: PageNetworkObserver = (
        observer if observer is not None else PageNetworkObserver()
    )
    if not isinstance(effective_observer, PageNetworkObserver):
        raise TypeError("observer 必须是 PageNetworkObserver 或 None")

    capture: CaptureOutcome = vision.capture_frame()
    if not isinstance(capture, CaptureOutcome):
        raise TypeError("vision.capture_frame() 未返回 CaptureOutcome")
    if not capture.ok or capture.frame is None:
        return SingleFrameDiagnostic(capture=capture)

    try:
        local_visit: PageVisit | None = effective_observer.observe_local(
            capture.frame, vision.ocr
        )
    except Exception as exc:
        return SingleFrameDiagnostic(
            capture=capture,
            error=f"局部观察异常：{type(exc).__name__}: {exc}",
        )
    if not include_full:
        return SingleFrameDiagnostic(capture=capture, local_visit=local_visit)

    try:
        screen: ScreenRead = vision.read_screen(capture.frame.image)
        if not isinstance(screen, ScreenRead):
            raise TypeError("vision.read_screen() 未返回 ScreenRead")
        full_visit: PageVisit | None = effective_observer.observe_full(screen)
    except Exception as exc:
        return SingleFrameDiagnostic(
            capture=capture,
            local_visit=local_visit,
            error=f"全图 OCR/锚点匹配异常：{type(exc).__name__}: {exc}",
        )
    return SingleFrameDiagnostic(
        capture=capture,
        local_visit=local_visit,
        screen=screen,
        full_visit=full_visit,
    )


def wait_for_target(
    vision: NavigationVisionPort,
    target: PageId,
    *,
    timeout_seconds: float,
    poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
    clock: NavigationClockPort | None = None,
    observer: PageNetworkObserver | None = None,
) -> PageWaitResult:
    """用 ``PageNavigationInterpreter`` 只读等待单个目标页面。"""
    if not isinstance(vision, NavigationVisionPort):
        raise TypeError("vision 必须是 NavigationVisionPort")
    if not isinstance(target, PageId):
        raise TypeError("target 必须是 PageId")
    if clock is not None and not isinstance(clock, NavigationClockPort):
        raise TypeError("clock 必须是 NavigationClockPort 或 None")
    if observer is not None and not isinstance(observer, PageNetworkObserver):
        raise TypeError("observer 必须是 PageNetworkObserver 或 None")
    effective_clock: NavigationClockPort = (
        clock if clock is not None else _MonotonicClock()
    )
    interpreter: PageNavigationInterpreter = PageNavigationInterpreter(
        vision=vision,
        clock=effective_clock,
        observer=observer,
    )
    return interpreter.wait_for(
        (target,),
        timeout_seconds=timeout_seconds,
        poll_interval_seconds=poll_interval_seconds,
    )


def _parse_page_id(text: str) -> PageId:
    try:
        return PageId(text)
    except ValueError as exc:
        choices: str = ", ".join(page_id.value for page_id in PageId)
        raise argparse.ArgumentTypeError(
            f"未知页面 {text!r}；可选值：{choices}"
        ) from exc


def _parse_positive_seconds(text: str) -> float:
    try:
        value: float = float(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"不是合法数字：{text!r}") from exc
    if not math.isfinite(value) or value <= 0.0:
        raise argparse.ArgumentTypeError(f"必须是正有限数：{text!r}")
    return value


def _build_parser() -> argparse.ArgumentParser:
    parser: argparse.ArgumentParser = argparse.ArgumentParser(
        prog="python -m nte_auction.new_app.diagnose",
        description=(
            "new_app 阶段 3.1 只读页面诊断：单帧观察或等待目标页面；"
            "不发送任何点击/按键/滚动。"
        ),
    )
    parser.add_argument(
        "--wait-for",
        metavar="PAGE_ID",
        type=_parse_page_id,
        default=None,
        help=(
            "使用 PageNavigationInterpreter 等待该页面（PageId 的 value，"
            "例如 auction_home）"
        ),
    )
    parser.add_argument(
        "--timeout",
        metavar="SECONDS",
        type=_parse_positive_seconds,
        default=10.0,
        help="等待超时秒数（仅 --wait-for，默认 10）",
    )
    parser.add_argument(
        "--poll-interval",
        metavar="SECONDS",
        type=_parse_positive_seconds,
        default=DEFAULT_POLL_INTERVAL_SECONDS,
        help=(
            "正常等待阶段的局部轮询间隔秒数"
            f"（仅 --wait-for，默认 {DEFAULT_POLL_INTERVAL_SECONDS}）"
        ),
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="单帧模式额外执行全图 OCR/解释与 observe_full 兜底观察",
    )
    return parser


def _format_capture_lines(outcome: CaptureOutcome) -> list[str]:
    lines: list[str] = []
    if outcome.window is not None:
        window: LocatedWindow = outcome.window
        lines.append(
            "窗口："
            f"title={window.title!r} hwnd={window.handle} "
            f"process={window.process_name} "
            f"client={window.client_rect.width}×{window.client_rect.height} "
            f"foreground={window.foreground} minimized={window.minimized}"
        )
    if not outcome.ok or outcome.frame is None:
        lines.append(f"抓屏：失败（{outcome.error or '未知原因'}）")
        return lines

    frame: Frame = outcome.frame
    quality: FrameQuality = frame.quality
    lines.append(
        "抓屏：成功 "
        f"frame_id={frame.frame_id} batch_id={frame.batch_id} "
        f"size={frame.image.width}×{frame.image.height} mode={frame.image.mode}"
    )
    lines.append(
        "画质："
        f"window_ok={quality.window_ok} foreground={quality.foreground} "
        f"stable={quality.stable} source={quality.source.value} "
        f"captured_at={frame.captured_at.isoformat()}"
    )
    if quality.notes:
        lines.append("画质备注：" + "；".join(quality.notes))
    return lines


def _format_visit(label: str, visit: PageVisit | None) -> str:
    if visit is None:
        return f"{label}：未命中已知页面"
    evidence: str = "、".join(visit.evidence) if visit.evidence else "无"
    return (
        f"{label}：page_id={visit.page_id.value} anchor_id={visit.anchor_id} "
        f"mode={visit.mode.value} evidence={evidence}"
    )


def _format_screen(screen: ScreenRead) -> str:
    issues: str = "；".join(screen.issues) if screen.issues else "无"
    return (
        "全图解释（旧 perception 分类参考）："
        f"page={screen.page.page.value} round_no={screen.page.round_no} "
        f"confidence={screen.page.confidence:.2f} "
        f"tokens={len(screen.tokens)} issues={issues}"
    )


def _run_single(*, include_full: bool) -> int:
    vision: LiveNavigationVision = LiveNavigationVision()
    diagnostic: SingleFrameDiagnostic = observe_once(
        vision, include_full=include_full
    )
    for line in _format_capture_lines(diagnostic.capture):
        print(line)
    if not diagnostic.capture.ok or diagnostic.capture.frame is None:
        if diagnostic.error is not None:
            print(f"诊断错误：{diagnostic.error}", file=sys.stderr)
        return 1
    print(_format_visit("局部观察", diagnostic.local_visit))
    if include_full and diagnostic.screen is not None:
        print(_format_screen(diagnostic.screen))
        print(_format_visit("全图兜底观察", diagnostic.full_visit))
    if diagnostic.error is not None:
        print(f"诊断错误：{diagnostic.error}", file=sys.stderr)
        return 1
    return 0


def _run_wait(
    target: PageId,
    *,
    timeout_seconds: float,
    poll_interval_seconds: float,
) -> int:
    vision: LiveNavigationVision = LiveNavigationVision()
    print(
        f"等待目标页面：{target.value} "
        f"timeout={timeout_seconds:g}s poll_interval={poll_interval_seconds:g}s"
    )
    result: PageWaitResult = wait_for_target(
        vision,
        target,
        timeout_seconds=timeout_seconds,
        poll_interval_seconds=poll_interval_seconds,
    )
    print(
        f"等待结果：status={result.status.value} "
        f"poll_count={result.poll_count} "
        f"elapsed={result.elapsed_seconds:.3f}s"
    )
    if result.visit is not None:
        print(_format_visit("命中页面", result.visit))
    if result.error is not None:
        print(f"等待错误：{result.error}", file=sys.stderr)
    return 0 if result.reached else 1


def main(argv: Sequence[str] | None = None) -> int:
    """只读页面诊断 CLI 主入口。"""
    parser: argparse.ArgumentParser = _build_parser()
    args: argparse.Namespace = parser.parse_args(
        list(argv) if argv is not None else None
    )
    wait_target: PageId | None = (
        args.wait_for if isinstance(args.wait_for, PageId) else None
    )
    timeout_seconds: float = float(args.timeout)
    poll_interval_seconds: float = float(args.poll_interval)
    include_full: bool = args.full is True

    if wait_target is not None and include_full:
        print(
            "--full 只用于单帧观察模式，不能与 --wait-for 同时使用",
            file=sys.stderr,
        )
        return 2
    try:
        if wait_target is not None:
            return _run_wait(
                wait_target,
                timeout_seconds=timeout_seconds,
                poll_interval_seconds=poll_interval_seconds,
            )
        return _run_single(include_full=include_full)
    except KeyboardInterrupt:
        print("只读页面诊断已中断", file=sys.stderr)
        return 130
    except Exception as exc:
        print(
            f"只读页面诊断失败：{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 1


__all__: list[str] = [
    "SingleFrameDiagnostic",
    "main",
    "observe_once",
    "wait_for_target",
]


if __name__ == "__main__":
    raise SystemExit(main())
