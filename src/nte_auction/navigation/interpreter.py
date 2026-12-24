"""页面导航解释器：按目标页等待与超时全图兜底观察。

本模块只负责“观察并等待界面到达目标页”，不发送点击/按键/滚动，也不替调用
方选择跳转边或执行恢复动作。调用方通过小型只读端口注入抓屏与 OCR 能力：

- 正常等待：每轮只抓单帧 → ``PageNetworkObserver.observe_local()`` 局部
  rec-only 锚点；未命中继续下一轮，不做整帧 stable 门，也不因未命中触发全图
  OCR；
- 超时兜底：只做一次抓屏并用全图 OCR 入口得到 ``ScreenRead`` →
  ``PageNetworkObserver.observe_full()``；恢复边与恢复动作留给后续阶段；
- 结果显式区分目标到达、超时识别到其它已知页、超时无法识别、用户停止、
  抓屏/OCR 异常，不向调用方抛出观察异常。

阶段 2.1 不接入旧运行路径；真实环境适配器需实现 ``NavigationLocalVisionPort``
（抓单帧、提供 ``OcrReader``）；仅超时兜底额外使用
``NavigationFullReadVisionPort``（读取全图 ``ScreenRead``），本模块自身无抓屏/OCR
副作用。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum

from nte_auction.perception.capture import CaptureOutcome
from nte_auction.perception.frame import Frame
from nte_auction.perception.hud import ScreenRead
from nte_auction.perception.ocr import OcrReader

from .model import PageGraph, PageId, PageVisit
from .observer import PageNetworkObserver
from .ports import (
    NavigationClockPort,
    NavigationFullReadVisionPort,
    NavigationLocalVisionPort,
    NavigationStopPort,
)

DEFAULT_POLL_INTERVAL_SECONDS: float = 0.10
"""局部轮询的默认间隔；调用方可按需要覆盖。"""


class PageWaitStatus(Enum):
    """目标页面等待结果类别。"""

    REACHED = "reached"
    """局部轮询或超时全图兜底已识别到目标页。"""

    TIMEOUT_KNOWN_PAGE = "timeout_known_page"
    """超时兜底全图识别到已知页面，但不是目标页。"""

    TIMEOUT_UNKNOWN = "timeout_unknown"
    """超时兜底全图未能识别到任何可匹配页面（UNKNOWN/占位锚点）。"""

    STOPPED = "stopped"
    """等待期间检测到用户停止请求。"""

    ERROR = "error"
    """抓屏或 OCR 抛出异常/返回非法结果。"""


@dataclass(frozen=True, slots=True)
class PageWaitResult:
    """一次目标页等待的结构化结果。"""

    status: PageWaitStatus
    targets: tuple[PageId, ...]
    visit: PageVisit | None = None
    elapsed_seconds: float = 0.0
    poll_count: int = 0
    error: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.status, PageWaitStatus):
            raise ValueError(f"非法 PageWaitStatus：{self.status!r}")
        if not isinstance(self.targets, tuple) or not self.targets:
            raise ValueError("PageWaitResult.targets 必须是非空 tuple")
        for target in self.targets:
            if not isinstance(target, PageId):
                raise ValueError("PageWaitResult.targets 元素必须是 PageId")
        if len(set(self.targets)) != len(self.targets):
            raise ValueError("PageWaitResult.targets 不能重复")
        if self.visit is not None and not isinstance(self.visit, PageVisit):
            raise ValueError("PageWaitResult.visit 必须是 PageVisit 或 None")
        if (
            not isinstance(self.elapsed_seconds, (int, float))
            or isinstance(self.elapsed_seconds, bool)
            or not math.isfinite(float(self.elapsed_seconds))
            or float(self.elapsed_seconds) < 0.0
        ):
            raise ValueError("PageWaitResult.elapsed_seconds 必须是非负有限数")
        if (
            not isinstance(self.poll_count, int)
            or isinstance(self.poll_count, bool)
            or self.poll_count < 0
        ):
            raise ValueError("PageWaitResult.poll_count 必须是非负 int")
        if self.error is not None and (
            not isinstance(self.error, str) or not self.error.strip()
        ):
            raise ValueError("PageWaitResult.error 必须是非空 str 或 None")

        if self.status is PageWaitStatus.REACHED:
            if self.visit is None or self.visit.page_id not in self.targets:
                raise ValueError("REACHED 结果必须带命中的目标页 PageVisit")
            if self.error is not None:
                raise ValueError("REACHED 结果不能带 error")
        elif self.status is PageWaitStatus.TIMEOUT_KNOWN_PAGE:
            if self.visit is None or self.visit.page_id in self.targets:
                raise ValueError("TIMEOUT_KNOWN_PAGE 必须带非目标的已知 PageVisit")
            if self.error is not None:
                raise ValueError("TIMEOUT_KNOWN_PAGE 结果不能带 error")
        elif self.status in (
            PageWaitStatus.TIMEOUT_UNKNOWN,
            PageWaitStatus.STOPPED,
        ):
            if self.visit is not None:
                raise ValueError("TIMEOUT_UNKNOWN/STOPPED 结果不能带 visit")
            if self.error is not None:
                raise ValueError("TIMEOUT_UNKNOWN/STOPPED 结果不能带 error")
        elif self.status is PageWaitStatus.ERROR:
            if self.visit is not None:
                raise ValueError("ERROR 结果不能带 visit")
            if self.error is None:
                raise ValueError("ERROR 结果必须带明确 error")

    @property
    def reached(self) -> bool:
        """是否已到达目标页。"""
        return self.status is PageWaitStatus.REACHED


class PageNavigationInterpreter:
    """在静态页面网络上等待目标界面；只读观察，不发送输入。"""

    _vision: NavigationLocalVisionPort
    _fallback_vision: NavigationFullReadVisionPort | None
    _ocr: OcrReader
    _observer: PageNetworkObserver
    _clock: NavigationClockPort
    _stop: NavigationStopPort | None

    def __init__(
        self,
        *,
        vision: NavigationLocalVisionPort,
        fallback_vision: NavigationFullReadVisionPort | None = None,
        clock: NavigationClockPort,
        stop: NavigationStopPort | None = None,
        observer: PageNetworkObserver | None = None,
    ) -> None:
        if not callable(getattr(vision, "capture_frame", None)):
            raise TypeError("vision 必须提供 capture_frame()")
        ocr: object = getattr(vision, "ocr", None)
        if not isinstance(ocr, OcrReader):
            raise TypeError("vision.ocr 必须是 OcrReader")
        if fallback_vision is not None and not callable(
            getattr(fallback_vision, "read_screen", None)
        ):
            raise TypeError("fallback_vision 必须提供 read_screen(image) 或为 None")
        if not callable(getattr(clock, "monotonic", None)):
            raise TypeError("clock 必须提供 monotonic()")
        if not callable(getattr(clock, "sleep", None)):
            raise TypeError("clock 必须提供 sleep(seconds)")
        if stop is not None and not callable(getattr(stop, "is_requested", None)):
            raise TypeError("stop 必须提供 is_requested() 或为 None")
        effective_observer: PageNetworkObserver = (
            observer if observer is not None else PageNetworkObserver()
        )
        if not isinstance(effective_observer, PageNetworkObserver):
            raise TypeError("observer 必须是 PageNetworkObserver 或 None")

        self._vision = vision
        self._fallback_vision = fallback_vision
        self._ocr = ocr
        self._observer = effective_observer
        self._clock = clock
        self._stop = stop

    @property
    def graph(self) -> PageGraph:
        """观察器使用的静态页面图；导航服务据此查找跳转边。"""
        return self._observer.graph

    def wait_for(
        self,
        targets: tuple[PageId, ...],
        *,
        timeout_seconds: float,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
    ) -> PageWaitResult:
        """等待目标页面集合中的任意一页出现。

        正常循环每轮只抓单帧并执行局部锚点 rec-only；未命中继续轮询。到达
        ``timeout_seconds`` 后只做一次全图兜底观察：抓单帧 → 全图 OCR →
        ``observe_full``。本方法不执行任何动作，也不触发恢复网络。
        """
        target_tuple: tuple[PageId, ...] = _validate_targets(targets)
        timeout: float = _validate_positive_seconds(
            "timeout_seconds", timeout_seconds
        )
        poll_interval: float = _validate_positive_seconds(
            "poll_interval_seconds", poll_interval_seconds
        )
        target_set: frozenset[PageId] = frozenset(target_tuple)
        started_at: float = self._now()
        deadline: float = started_at + timeout
        poll_count: int = 0

        while True:
            if self._stop_requested():
                return self._result(
                    PageWaitStatus.STOPPED,
                    target_tuple,
                    started_at=started_at,
                    poll_count=poll_count,
                )

            poll_count += 1
            try:
                outcome: CaptureOutcome = self._vision.capture_frame()
            except Exception as exc:
                return self._error_result(
                    target_tuple,
                    started_at=started_at,
                    poll_count=poll_count,
                    error=f"抓屏异常：{_exception_text(exc)}",
                )
            if not isinstance(outcome, CaptureOutcome):
                return self._error_result(
                    target_tuple,
                    started_at=started_at,
                    poll_count=poll_count,
                    error="抓屏异常：capture_frame() 未返回 CaptureOutcome",
                )
            if self._stop_requested():
                return self._result(
                    PageWaitStatus.STOPPED,
                    target_tuple,
                    started_at=started_at,
                    poll_count=poll_count,
                )

            if outcome.ok and outcome.frame is not None:
                try:
                    visit: PageVisit | None = self._observer.observe_local(
                        outcome.frame, self._ocr
                    )
                except Exception as exc:
                    return self._error_result(
                        target_tuple,
                        started_at=started_at,
                        poll_count=poll_count,
                        error=f"局部 OCR 异常：{_exception_text(exc)}",
                    )
                if self._stop_requested():
                    return self._result(
                        PageWaitStatus.STOPPED,
                        target_tuple,
                        started_at=started_at,
                        poll_count=poll_count,
                    )
                if visit is not None and visit.page_id in target_set:
                    return self._result(
                        PageWaitStatus.REACHED,
                        target_tuple,
                        started_at=started_at,
                        poll_count=poll_count,
                        visit=visit,
                    )

            now: float = self._now()
            if now >= deadline:
                break
            self._clock.sleep(min(poll_interval, deadline - now))

        return self._observe_timeout(
            target_tuple,
            target_set,
            started_at=started_at,
            poll_count=poll_count,
        )

    # ------------------------------------------------------------------ 超时兜底
    def _observe_timeout(
        self,
        target_tuple: tuple[PageId, ...],
        target_set: frozenset[PageId],
        *,
        started_at: float,
        poll_count: int,
    ) -> PageWaitResult:
        """超时后的单次全图兜底观察；不执行恢复动作。"""
        if self._stop_requested():
            return self._result(
                PageWaitStatus.STOPPED,
                target_tuple,
                started_at=started_at,
                poll_count=poll_count,
            )
        if self._fallback_vision is None:
            return self._error_result(
                target_tuple,
                started_at=started_at,
                poll_count=poll_count,
                error="超时兜底未注入全屏视觉端口（fallback_vision），无法识别当前页面",
            )

        try:
            outcome: CaptureOutcome = self._vision.capture_frame()
        except Exception as exc:
            return self._error_result(
                target_tuple,
                started_at=started_at,
                poll_count=poll_count,
                error=f"超时兜底抓屏异常：{_exception_text(exc)}",
            )
        if not isinstance(outcome, CaptureOutcome):
            return self._error_result(
                target_tuple,
                started_at=started_at,
                poll_count=poll_count,
                error="超时兜底抓屏异常：capture_frame() 未返回 CaptureOutcome",
            )
        if not outcome.ok or outcome.frame is None:
            detail: str = outcome.error or "抓屏失败"
            return self._error_result(
                target_tuple,
                started_at=started_at,
                poll_count=poll_count,
                error=f"超时兜底抓屏失败：{detail}",
            )
        if self._stop_requested():
            return self._result(
                PageWaitStatus.STOPPED,
                target_tuple,
                started_at=started_at,
                poll_count=poll_count,
            )

        frame: Frame = outcome.frame
        quality_issue: str | None = _frame_quality_issue(frame)
        if quality_issue is not None:
            return self._error_result(
                target_tuple,
                started_at=started_at,
                poll_count=poll_count,
                error=f"超时兜底抓屏质量不可用：{quality_issue}",
            )

        try:
            screen: ScreenRead = self._fallback_vision.read_screen(frame.image)
        except Exception as exc:
            return self._error_result(
                target_tuple,
                started_at=started_at,
                poll_count=poll_count,
                error=f"超时兜底全图 OCR 异常：{_exception_text(exc)}",
            )
        if not isinstance(screen, ScreenRead):
            return self._error_result(
                target_tuple,
                started_at=started_at,
                poll_count=poll_count,
                error=(
                    "超时兜底全图 OCR 异常：read_screen() 未返回 ScreenRead"
                ),
            )
        if self._stop_requested():
            return self._result(
                PageWaitStatus.STOPPED,
                target_tuple,
                started_at=started_at,
                poll_count=poll_count,
            )

        try:
            visit: PageVisit | None = self._observer.observe_full(screen)
        except Exception as exc:
            return self._error_result(
                target_tuple,
                started_at=started_at,
                poll_count=poll_count,
                error=f"超时兜底全图锚点匹配异常：{_exception_text(exc)}",
            )
        if self._stop_requested():
            return self._result(
                PageWaitStatus.STOPPED,
                target_tuple,
                started_at=started_at,
                poll_count=poll_count,
            )
        if visit is None:
            return self._result(
                PageWaitStatus.TIMEOUT_UNKNOWN,
                target_tuple,
                started_at=started_at,
                poll_count=poll_count,
            )
        if visit.page_id in target_set:
            return self._result(
                PageWaitStatus.REACHED,
                target_tuple,
                started_at=started_at,
                poll_count=poll_count,
                visit=visit,
            )
        return self._result(
            PageWaitStatus.TIMEOUT_KNOWN_PAGE,
            target_tuple,
            started_at=started_at,
            poll_count=poll_count,
            visit=visit,
        )

    # ------------------------------------------------------------------ 结果构造
    def _result(
        self,
        status: PageWaitStatus,
        targets: tuple[PageId, ...],
        *,
        started_at: float,
        poll_count: int,
        visit: PageVisit | None = None,
        error: str | None = None,
    ) -> PageWaitResult:
        return PageWaitResult(
            status=status,
            targets=targets,
            visit=visit,
            elapsed_seconds=self._elapsed(started_at),
            poll_count=poll_count,
            error=error,
        )

    def _error_result(
        self,
        targets: tuple[PageId, ...],
        *,
        started_at: float,
        poll_count: int,
        error: str,
    ) -> PageWaitResult:
        return self._result(
            PageWaitStatus.ERROR,
            targets,
            started_at=started_at,
            poll_count=poll_count,
            error=error,
        )

    # ------------------------------------------------------------------ 时间/停止
    def _now(self) -> float:
        return float(self._clock.monotonic())

    def _elapsed(self, started_at: float) -> float:
        elapsed: float = self._now() - started_at
        return elapsed if elapsed > 0.0 else 0.0

    def _stop_requested(self) -> bool:
        return self._stop is not None and bool(self._stop.is_requested())


def _validate_targets(targets: object) -> tuple[PageId, ...]:
    if not isinstance(targets, tuple) or not targets:
        raise ValueError("targets 必须是非空 tuple[PageId, ...]")
    for target in targets:
        if not isinstance(target, PageId):
            raise ValueError(f"targets 元素必须是 PageId：{target!r}")
    if len(set(targets)) != len(targets):
        raise ValueError("targets 不能重复")
    return targets


def _validate_positive_seconds(name: str, value: object) -> float:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(float(value))
        or float(value) <= 0.0
    ):
        raise ValueError(f"{name} 必须是正有限数：{value!r}")
    return float(value)


def _frame_quality_issue(frame: Frame) -> str | None:
    quality = frame.quality
    issues: list[str] = []
    if not quality.window_ok:
        issues.append("窗口异常")
    if not quality.foreground:
        issues.append("窗口不在前台")
    return "、".join(issues) if issues else None


def _exception_text(exc: Exception) -> str:
    return f"{type(exc).__name__}: {exc}"


__all__: list[str] = [
    "DEFAULT_POLL_INTERVAL_SECONDS",
    "PageNavigationInterpreter",
    "PageWaitResult",
    "PageWaitStatus",
]
