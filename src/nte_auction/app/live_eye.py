"""P7 真实眼睛：把只读抓屏/OCR/网格合并与仪器面板编排接到 ``EyePort``。

边界（重要）：

- 抓屏/OCR/页面与 HUD 读取沿用 P3/P4 的 ``ReadOnlyInterpreter``、
  ``capture`` 与 adapter；本模块不重写识别规则，也不根据估价反推身份。
- 回合网格需要滚动到顶/中/底三页；这时会调用 ``GameHand.scroll_grid``（仅滚动
  网格滚动条，不改变拍卖决策）。准备阶段的仪器栏编排由 ``LiveSetupController``
  负责，不在眼睛内打开/关闭仪器面板。除此之外不发送任何输入。
- ``read_round`` 的 ``used_instrument_this_round`` 来自 :class:`LiveRoundContext`
  中“手已返回 SENT 的本回合道具使用”证据；不以屏幕日志猜测。
  DARK R2+ 的 ``own_bidding_history`` 由中枢从已完成回合真实出价记录生成，
  不在本模块拼凑。
- 任何观察异常、质量不足、同回合/页面校验失败都返回 ``None`` 或未知页面，
  fail-closed 交给中枢等待/超时；不抛到工作线程顶层、不伪造观测。
"""

from __future__ import annotations

import logging
import json
import re
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol, runtime_checkable

from PIL import Image, ImageChops, ImageStat

from nte_auction.adapter.perception import (
    PerceptionAssemblyError,
    bid_amount_observation_from_read,
    page_observation_from_read,
    report_observation_from_read,
    round_observation_from_read,
    settlement_observation_from_read,
)
from nte_auction.agent.layout import GridScrollTarget
from nte_auction.automation.ports import ClockPort
from nte_auction.common.log import get_logger
from nte_auction.domain.actions import DispatchStatus, InputReceipt
from nte_auction.domain.enums import (
    InstrumentGroup,
    InstrumentId,
    PageKind,
)
from nte_auction.domain.observations import (
    BidAmountObservation,
    PageObservation,
    ReportObservation,
    RoundObservation,
    SettlementObservation,
)
from nte_auction.models.bidding import AssistantRole
from nte_auction.models.contracts import FieldBuff
from nte_auction.perception.frame import Frame, FrameQuality
from nte_auction.perception.capture import CurrentWindowCheck, capture_client, find_game_window
from nte_auction.perception.grid import (
    GRID_STITCHED_BOX,
    GRID_VIEW_BOX,
    GridCaptureResult,
    grid_item_debug_dict,
)
from nte_auction.perception.hud import (
    HomeOverlay,
    ReadOnlyInterpreter,
    RoundDisplayMode,
    RoundHudObservation,
    RoundOverlay,
    ScreenRead,
    SetupHudObservation,
)
from nte_auction.perception.observations import round_instrument_cards
from nte_auction.perception.observe import FrameObservation, merge_observed_grid, observe_live
from nte_auction.perception.quick_probe import quick_bid_amount, quick_page_observation

from .live_context import LiveRoundContext

_LOGGER: logging.Logger = get_logger("app.live_eye")
_STABILITY_SLEEP_SECONDS: float = 0.18
_STABLE_ATTEMPTS: int = 2
_SCROLL_ATTEMPTS: int = 2
# 只缓存“完整/可信回合页”的最近一次全图 OCR 观察，供同一回合内相邻几步复用。
# P7 实测单回合倒计时约 40 秒、整页 OCR 约 3.3~4.1 秒，因此缓存必须覆盖
# start_game→run_round→instrument wait 及 read_round→bid plan 的连续等待；
# 1.5 秒内无输入且未重新观察才复用。任何本模块滚动/面板动作立即失效；外部手
# 动作耗时（仪器使用约 2~3 秒、清空+输入约 2 秒）超过 TTL；金额回读前显式失效；
# 超时后必走真实抓屏（见 P7 报告“观察缓存边界”）。
_CACHE_TTL_SECONDS: float = 1.5
_CAPTURE_STABILITY_INTERVAL_SECONDS: float = 0.15
_CAPTURE_STABILITY_MEAN_ABS_DIFF: float = 0.75
# 网格 ROI 里已揭示藏品的轮廓本身带有持续微光/呼吸动画：两帧只差轮廓亮度时，
# 平均绝对差会超过 0.75，但画面没有任何位移。此时若直接判 unstable，会把
# “轮廓在闪”误当成“页面还在滚”，导致每次采样都在 grid_top 失败并反复预滚。
# 超阈值帧只有在同时满足以下三项时才按“轮廓微光”接受：
#   1) 原差值有上限（≤6.0，实测动画最高 2.288），不是大范围换页/遮挡；
#   2) ±3px 平移匹配不能更好（原位差 ≤ 最佳非零位移匹配×0.75），排除真实
#      滚动（1px 以及 0.5/0.75px 可辨亚像素位移）；
#   3) ≥90% 差异能量集中在强梯度边缘的 2px 带内，带外平均差 ≤0.20，排除
#      整块白斑、全局亮度变化、换回合等非轮廓变化。
_CAPTURE_STABILITY_MAX_SHIFT_PX: int = 3
_CAPTURE_STABILITY_SHIMMER_MAX_MEAN_ABS_DIFF: float = 6.0
_CAPTURE_STABILITY_ZERO_SHIFT_MAX_RATIO: float = 0.75
_CAPTURE_STABILITY_EDGE_GRADIENT: float = 32.0
_CAPTURE_STABILITY_EDGE_BAND_RADIUS: int = 2
_CAPTURE_STABILITY_EDGE_ENERGY_MIN: float = 0.90
_CAPTURE_STABILITY_OUTSIDE_EDGE_MAD_MAX: float = 0.20
_SAFE_TOKEN_RE: re.Pattern[str] = re.compile(r"[^A-Za-z0-9._-]+")
# 结算观测 P3 适配器只需要这些 HUD 字段；胜者帮手（他人角色，可能只显示图标）
# 与资产等展示字段缺失不应否掉已完整的成交价/真值信息（P7 实机：胜者帮手为
# 「浔」时 OCR 读成单字，assistant=UNKNOWN，但其他字段与三页真值完整）。
_SETTLEMENT_REQUIRED_FIELD_PREFIXES: tuple[str, ...] = (
    "winner_name:",
    "deal_price:",
    "actual_value:",
    "profit_loss:",
    "bonus:",
    "system_estimate:",
)


def _mean_abs_image_difference(first: Image.Image, second: Image.Image) -> float:
    """两帧逐通道平均绝对像素差（0..255）；尺寸/模式不一致视为最大差异。"""
    if first.size != second.size or first.mode != second.mode:
        return 255.0
    difference: Image.Image = ImageChops.difference(first, second)
    means: list[float] = ImageStat.Stat(difference).mean
    if not means:
        return 255.0
    return sum(means) / len(means)


def _shifted_mean_abs_image_difference(
    first: Image.Image,
    second: Image.Image,
    dx: int,
    dy: int,
) -> float:
    """``first`` 平移 (dx,dy) 后与 ``second`` 在重叠区逐通道平均绝对差。

    只比较两图重叠部分，保证“滚动一像素后对齐”的差异确实接近 0；
    调用方对所有小位移取最小值，用来判断两个无位移假设哪个更可信。
    """
    if first.size != second.size or first.mode != second.mode:
        return 255.0
    width, height = first.size
    left = max(0, dx)
    top = max(0, dy)
    right = min(width, width + dx)
    bottom = min(height, height + dy)
    if right <= left or bottom <= top:
        return 255.0
    aligned_first: Image.Image = first.crop(
        (left - dx, top - dy, right - dx, bottom - dy)
    )
    aligned_second: Image.Image = second.crop((left, top, right, bottom))
    return _mean_abs_image_difference(aligned_first, aligned_second)


@dataclass(frozen=True, slots=True)
class _GridStabilityAssessment:
    """网格 ROI 两帧的稳定性判定结果（保留指标供诊断与回归）。"""

    stable: bool
    mean_abs_diff: float
    best_shift: tuple[int, int] | None
    best_shift_mean_abs_diff: float | None
    tolerated_shimmer: bool = False
    edge_energy_fraction: float | None = None
    outside_edge_mad: float | None = None


def _outline_localized_change(
    first_image: Image.Image, second_image: Image.Image
) -> tuple[float, float]:
    """返回（强梯度边缘带内差异能量占比，边缘带外逐通道平均绝对差）。

    “轮廓微光”只会改变已有藏品边界的亮度：差异能量集中在强梯度边缘附近，
    图案内部、空格与网格线几乎不变。换回合、白斑或全局亮度变化都不满足
    这一局域性。这里的“边缘带”取两帧 Sobel 梯度最大值的强边缘并外扩 2px。
    """
    import cv2
    import numpy as np

    first: np.ndarray = np.asarray(first_image, dtype=np.uint8)
    second: np.ndarray = np.asarray(second_image, dtype=np.uint8)
    absolute: np.ndarray = np.abs(
        first.astype(np.int16) - second.astype(np.int16)
    ).astype(np.float32)
    total: float = float(absolute.sum())
    if total <= 0.0:
        return 1.0, 0.0
    first_gray: np.ndarray = cv2.cvtColor(first, cv2.COLOR_RGB2GRAY).astype(np.float32)
    second_gray: np.ndarray = cv2.cvtColor(second, cv2.COLOR_RGB2GRAY).astype(
        np.float32
    )
    first_gradient: np.ndarray = cv2.magnitude(
        cv2.Sobel(first_gray, cv2.CV_32F, 1, 0, ksize=3),
        cv2.Sobel(first_gray, cv2.CV_32F, 0, 1, ksize=3),
    )
    second_gradient: np.ndarray = cv2.magnitude(
        cv2.Sobel(second_gray, cv2.CV_32F, 1, 0, ksize=3),
        cv2.Sobel(second_gray, cv2.CV_32F, 0, 1, ksize=3),
    )
    strong_edges: np.ndarray = (
        np.maximum(first_gradient, second_gradient)
        > _CAPTURE_STABILITY_EDGE_GRADIENT
    )
    radius: int = _CAPTURE_STABILITY_EDGE_BAND_RADIUS
    kernel: np.ndarray = np.ones((radius * 2 + 1, radius * 2 + 1), dtype=np.uint8)
    edge_band: np.ndarray = (
        cv2.dilate(strong_edges.astype(np.uint8), kernel) > 0
    )
    inside_energy: float = float(absolute[edge_band].sum())
    outside: np.ndarray = ~edge_band
    outside_mean: float = (
        float(absolute[outside].mean()) if bool(outside.any()) else 0.0
    )
    return inside_energy / total, outside_mean


def _assess_grid_stability(
    first_image: Image.Image, second_image: Image.Image
) -> _GridStabilityAssessment:
    """判断两帧网格 ROI 是否无位移；允许已揭示轮廓的亮度微光。"""
    raw_diff: float = _mean_abs_image_difference(first_image, second_image)
    if raw_diff <= _CAPTURE_STABILITY_MEAN_ABS_DIFF:
        return _GridStabilityAssessment(True, raw_diff, None, None)
    best_shift: tuple[int, int] | None = None
    best_diff: float = 255.0
    for dy in range(-_CAPTURE_STABILITY_MAX_SHIFT_PX, _CAPTURE_STABILITY_MAX_SHIFT_PX + 1):
        for dx in range(-_CAPTURE_STABILITY_MAX_SHIFT_PX, _CAPTURE_STABILITY_MAX_SHIFT_PX + 1):
            if dx == 0 and dy == 0:
                continue
            shifted_diff: float = _shifted_mean_abs_image_difference(
                first_image, second_image, dx, dy
            )
            if shifted_diff < best_diff:
                best_diff = shifted_diff
                best_shift = (dx, dy)
    edge_energy_fraction, outside_edge_mad = _outline_localized_change(
        first_image, second_image
    )
    tolerated: bool = (
        raw_diff <= _CAPTURE_STABILITY_SHIMMER_MAX_MEAN_ABS_DIFF
        and best_shift is not None
        and best_diff > 0.0
        and raw_diff
        <= best_diff * _CAPTURE_STABILITY_ZERO_SHIFT_MAX_RATIO
        and edge_energy_fraction >= _CAPTURE_STABILITY_EDGE_ENERGY_MIN
        and outside_edge_mad <= _CAPTURE_STABILITY_OUTSIDE_EDGE_MAD_MAX
    )
    return _GridStabilityAssessment(
        tolerated,
        raw_diff,
        best_shift,
        best_diff,
        tolerated_shimmer=tolerated,
        edge_energy_fraction=edge_energy_fraction,
        outside_edge_mad=outside_edge_mad,
    )


def _grid_stability_failure_note(result: _GridStabilityAssessment) -> str:
    """把不稳定的量化原因写进 last_error，避免只剩泛化“无稳定截图”。"""
    if result.best_shift is None or result.best_shift_mean_abs_diff is None:
        return (
            "两次抓屏网格区域不稳定"
            f"（mean_abs_diff={result.mean_abs_diff:.3f}；未找到可比较的位移）"
    )
    dx, dy = result.best_shift
    reasons: list[str] = []
    if result.mean_abs_diff > _CAPTURE_STABILITY_SHIMMER_MAX_MEAN_ABS_DIFF:
        reasons.append(
            f"原差超过轮廓微光上限 {_CAPTURE_STABILITY_SHIMMER_MAX_MEAN_ABS_DIFF:.1f}"
        )
    if (
        result.best_shift_mean_abs_diff <= 0.0
        or result.mean_abs_diff
        > result.best_shift_mean_abs_diff
        * _CAPTURE_STABILITY_ZERO_SHIFT_MAX_RATIO
    ):
        reasons.append("无位移并未明显占优")
    boundary: str = ""
    if result.edge_energy_fraction is not None and result.outside_edge_mad is not None:
        if result.edge_energy_fraction < _CAPTURE_STABILITY_EDGE_ENERGY_MIN:
            reasons.append("差异未集中在强梯度边缘带")
        if result.outside_edge_mad > _CAPTURE_STABILITY_OUTSIDE_EDGE_MAD_MAX:
            reasons.append("边缘带外仍有明显变化")
        boundary = (
            f"；边缘带内差异能量={result.edge_energy_fraction:.1%}，"
            f"带外MAD={result.outside_edge_mad:.3f}"
        )
    reason: str = "；".join(reasons) or "未满足轮廓微光条件"
    return (
        "两次抓屏网格区域不稳定"
        f"（mean_abs_diff={result.mean_abs_diff:.3f}；"
        f"最小位移匹配={result.best_shift_mean_abs_diff:.3f}@({dx:+d},{dy:+d})，"
        f"{reason}{boundary}）"
    )


@runtime_checkable
class ScreenObserver(Protocol):
    """可注入的单帧稳定观察接口（生产实现见 :class:`LiveScreenObserver`）。"""

    @property
    def last_error(self) -> str | None: ...

    def observe(self, *, frame_id: int, batch_id: int) -> FrameObservation | None: ...

    def capture_stable(
        self,
        *,
        frame_id: int,
        batch_id: int,
        roi: tuple[int, int, int, int] | None = None,
    ) -> Frame | None: ...


class LiveScreenObserver:
    """把 ``perception.observe.observe_live`` 包装成可测试的观察端口。

    每次调用会连续抓两帧确认稳定并解释；抓屏/OCR 异常转成 ``None`` +
    ``last_error``，不向中枢抛出（由中枢按超时/阻断处理）。
    """

    _interpreter: ReadOnlyInterpreter
    _last_error: str | None
    _last_grid_pair: tuple[Image.Image, Image.Image] | None
    _last_grid_assessment: _GridStabilityAssessment | None

    def __init__(self, interpreter: ReadOnlyInterpreter | None = None) -> None:
        self._interpreter = (
            interpreter if interpreter is not None else ReadOnlyInterpreter()
        )
        self._last_error = None
        self._last_grid_pair = None
        self._last_grid_assessment = None

    @property
    def last_error(self) -> str | None:
        return self._last_error

    @property
    def last_grid_pair(self) -> tuple[Image.Image, Image.Image] | None:
        """最近一次网格 ROI 不稳定对的 (first, second) 裁切（供失败诊断落盘）。"""
        return self._last_grid_pair

    @property
    def last_grid_assessment(self) -> _GridStabilityAssessment | None:
        """最近一次网格 ROI 不稳定对的量化判据。"""
        return self._last_grid_assessment

    def warmup(self) -> str | None:
        """在预检中加载 OCR 引擎并跑一帧空白图；失败返回中文错误，不抓屏。"""
        try:
            self._interpreter.interpret(Image.new("RGB", (1920, 1080), (0, 0, 0)))
        except Exception as exc:
            self._last_error = f"OCR 引擎不可用：{type(exc).__name__}: {exc}"
            return self._last_error
        self._last_error = None
        return None

    def observe(self, *, frame_id: int, batch_id: int) -> FrameObservation | None:
        try:
            captured = observe_live(
                self._interpreter,
                frame_id=frame_id,
                batch_id=batch_id,
            )
        except Exception as exc:
            self._last_error = f"抓屏/识别异常 {type(exc).__name__}: {exc}"
            _LOGGER.exception("真实眼睛抓屏/识别失败（frame=%s batch=%s）", frame_id, batch_id)
            return None
        if captured.observation is None:
            self._last_error = captured.capture.error or "抓屏未产生可用观察"
            _LOGGER.warning(
                "真实眼睛未取得观察（frame=%s batch=%s）：%s",
                frame_id,
                batch_id,
                self._last_error,
            )
            return None
        self._last_error = None
        return captured.observation

    def capture_stable(
        self,
        *,
        frame_id: int,
        batch_id: int,
        roi: tuple[int, int, int, int] | None = None,
    ) -> Frame | None:
        """连续抓两帧确认稳定，返回 1920×1080 ``Frame``；**不做 OCR**（网格页快速采样）。

        质量闸门与 ``observe_live`` 相同（两次抓屏平均绝对差 ≤0.75）；网格采样
        传入 ``roi`` 时只比较网格 10×10 可视区域。网格 ROI 超阈值时还要求
        “无小位移 + 差异只集中在强边缘带”才按已揭示轮廓的微光动画接受；换页、
        真实滚动（1px 及可辨的 0.5/0.75px 亚像素）或白斑/全局亮度变化仍判不稳定
        （P7 报告 §5.15）。
        窗口不在前台/已最小化时 ``capture_client`` 在抓屏前拒绝。任何异常转成
        ``None`` + ``last_error``，不向中枢抛出。
        """
        try:
            window = find_game_window()
            if window is None:
                self._last_error = "未找到异环游戏窗口"
                return None
            first = capture_client(
                window,
                frame_id=frame_id,
                batch_id=batch_id,
                require_foreground=True,
                validate_current=CurrentWindowCheck.ALWAYS,
            )
            if not first.ok or first.frame is None:
                self._last_error = first.error or "抓屏失败"
                return None
            time.sleep(_CAPTURE_STABILITY_INTERVAL_SECONDS)
            second = capture_client(
                window,
                frame_id=frame_id,
                batch_id=batch_id,
                require_foreground=True,
                validate_current=CurrentWindowCheck.ALWAYS,
            )
            if not second.ok or second.frame is None:
                self._last_error = second.error or "第二次抓屏失败"
                return None
            first_image: Image.Image = first.frame.image
            second_image: Image.Image = second.frame.image
            if roi is not None:
                first_image = first_image.crop(roi)
                second_image = second_image.crop(roi)
                assessment: _GridStabilityAssessment = _assess_grid_stability(
                    first_image, second_image
                )
                stable = assessment.stable
                unstable_note: str = (
                    "" if stable else _grid_stability_failure_note(assessment)
                )
                if stable:
                    self._last_grid_pair = None
                    self._last_grid_assessment = None
                else:
                    self._last_grid_pair = (
                        first_image.copy(),
                        second_image.copy(),
                    )
                    self._last_grid_assessment = assessment
                if assessment.tolerated_shimmer:
                    best_shift: tuple[int, int] | None = assessment.best_shift
                    best_diff: float | None = assessment.best_shift_mean_abs_diff
                    _LOGGER.info(
                        "网格抓屏按“轮廓微光”接受（frame=%s）："
                        "mean_abs_diff=%.3f，最小位移匹配=%s@%s，"
                        "边缘带内差异能量=%.1f%%，带外MAD=%.3f",
                        frame_id,
                        assessment.mean_abs_diff,
                        "n/a" if best_diff is None else f"{best_diff:.3f}",
                        best_shift,
                        (assessment.edge_energy_fraction or 0.0) * 100.0,
                        assessment.outside_edge_mad or 0.0,
                    )
            else:
                self._last_grid_pair = None
                self._last_grid_assessment = None
                stable = (
                    _mean_abs_image_difference(first_image, second_image)
                    <= _CAPTURE_STABILITY_MEAN_ABS_DIFF
                )
                unstable_note = "" if stable else "两次抓屏画面差异超过阈值"
            quality: FrameQuality = replace(
                second.frame.quality,
                stable=stable,
                notes=() if stable else (f"{unstable_note}，stable=False",),
            )
            frame: Frame = replace(second.frame, quality=quality)
            self._last_error = None if stable else unstable_note
            return frame
        except Exception as exc:
            self._last_error = f"抓屏异常 {type(exc).__name__}: {exc}"
            _LOGGER.exception("真实眼睛稳定抓屏失败（frame=%s batch=%s）", frame_id, batch_id)
            return None

    def probe_page(
        self, *, frame_id: int, batch_id: int
    ) -> PageObservation | None:
        """快速页面探针：稳定抓屏 + 固定小区域 OCR；无法确认返回 None→全图回退。"""
        frame: Frame | None = self.capture_stable(
            frame_id=frame_id, batch_id=batch_id
        )
        if frame is None:
            return None
        try:
            return quick_page_observation(frame, self._interpreter)
        except Exception as exc:
            self._last_error = f"快速页面探针异常 {type(exc).__name__}: {exc}"
            _LOGGER.exception("快速页面探针异常")
            return None

    def probe_bid_amount(
        self, *, frame_id: int, batch_id: int
    ) -> BidAmountObservation | None:
        """快速出价回读：稳定抓屏 + 声明/金额区域 OCR；失败返回 None→全图回退。"""
        frame: Frame | None = self.capture_stable(
            frame_id=frame_id, batch_id=batch_id
        )
        if frame is None:
            return None
        try:
            return quick_bid_amount(frame, self._interpreter)
        except Exception as exc:
            self._last_error = f"快速金额回读异常 {type(exc).__name__}: {exc}"
            _LOGGER.exception("快速金额回读异常")
            return None


@runtime_checkable
class InspectionHand(Protocol):
    """真实眼睛需要的只读编排动作（由 ``GameHand`` 实现）。"""

    def scroll_grid(
        self, attempt_id: str, target: GridScrollTarget
    ) -> InputReceipt: ...

    def flush_grid_scrollbar(self, attempt_id: str) -> InputReceipt: ...

    def skip_settlement_animation(self, attempt_id: str) -> InputReceipt: ...


class GameEye:
    """真实 ``EyePort`` 实现；供 ``RealRunSessionFactory`` 注入 ``AutomationEngine``。"""

    _hand: InspectionHand
    _observer: ScreenObserver
    _clock: ClockPort
    _context: LiveRoundContext
    _expected_group: InstrumentGroup
    _attempt_prefix: str
    _batch_seq: int
    _frame_seq: int
    _attempt_seq: int
    _last_error: str | None
    _assistant: AssistantRole
    _last_round_read: ScreenRead | None
    _last_round_no: int
    _last_round_buff: FieldBuff | None
    _self_name: str | None
    _active_batch: int
    _round_cache: tuple[float, FrameObservation] | None
    _quick_page_cache: tuple[float, PageObservation] | None
    _failure_capture_dir: Path | None
    _grid_debug_dir: Path | None

    def __init__(
        self,
        *,
        hand: InspectionHand,
        clock: ClockPort,
        expected_group: InstrumentGroup,
        context: LiveRoundContext | None = None,
        observer: ScreenObserver | None = None,
        run_id: str = "live-eye",
        failure_capture_dir: Path | None = None,
        grid_debug_dir: Path | None = None,
    ) -> None:
        if not isinstance(expected_group, InstrumentGroup):
            raise TypeError("expected_group 必须是 InstrumentGroup")
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("run_id 必须是非空 str")
        if failure_capture_dir is not None and not isinstance(
            failure_capture_dir, Path
        ):
            raise TypeError("failure_capture_dir 必须是 Path 或 None")
        if grid_debug_dir is not None and not isinstance(grid_debug_dir, Path):
            raise TypeError("grid_debug_dir 必须是 Path 或 None")
        self._hand = hand
        self._observer = observer if observer is not None else LiveScreenObserver()
        self._clock = clock
        self._context = context if context is not None else LiveRoundContext()
        self._expected_group = expected_group
        self._attempt_prefix = f"{run_id}-eye"
        self._batch_seq = 0
        self._frame_seq = 0
        self._attempt_seq = 0
        self._last_error = None
        self._assistant = AssistantRole.UNKNOWN
        self._last_round_read = None
        self._last_round_no = 0
        self._last_round_buff = None
        self._self_name = None
        self._active_batch = 0
        self._round_cache = None
        self._quick_page_cache = None
        self._failure_capture_dir = failure_capture_dir
        self._grid_debug_dir = grid_debug_dir

    # ------------------------------------------------------------------ 只读诊断
    @property
    def last_error(self) -> str | None:
        """最近一次观察失败/拒绝的中文原因；成功后不清空，便于运行日志诊断。"""
        return self._last_error

    @property
    def expected_group(self) -> InstrumentGroup:
        return self._expected_group

    # ------------------------------------------------------------------ EyePort
    def sample_page(self) -> PageObservation:
        cached: PageObservation | None = self._cached_round_page()
        if cached is not None:
            return cached
        quick_cached: PageObservation | None = self._cached_quick_page()
        if quick_cached is not None:
            return quick_cached
        probe = getattr(self._observer, "probe_page", None)
        if callable(probe):
            self._frame_seq += 1
            try:
                fast_page: PageObservation | None = probe(
                    frame_id=self._frame_seq, batch_id=self._next_batch()
                )
            except Exception as exc:
                self._note_error(f"快速页面探针异常：{type(exc).__name__}: {exc}")
                fast_page = None
            if fast_page is not None:
                self._quick_page_cache = (self._clock.monotonic(), fast_page)
                return fast_page
        obs: FrameObservation | None = self._observe_once()
        if obs is None:
            return PageObservation(
                page=PageKind.UNKNOWN,
                round_no=0,
                stable=False,
                foreground=False,
                window_ok=False,
            )
        self._learn_from_read(obs.read)
        try:
            page: PageObservation = page_observation_from_read(
                obs.read, obs.frame.quality
            )
        except Exception as exc:
            self._note_error(f"页面观测构造失败：{type(exc).__name__}: {exc}")
            return PageObservation(
                page=PageKind.UNKNOWN,
                round_no=0,
                stable=False,
                foreground=False,
                window_ok=False,
            )
        if (
            page.page is PageKind.AUCTION_ROUND
            and 1 <= page.round_no <= 6
            and obs.frame.quality.is_trustworthy
            and self._round_readiness(obs.read, page.round_no)[0] is not None
        ):
            self._round_cache = (self._clock.monotonic(), obs)
        return page

    def read_round(self) -> RoundObservation | None:
        initial_obs: FrameObservation | None = self._cached_round_observation()
        top_hud: RoundHudObservation | None = None
        round_no: int = 0
        if initial_obs is not None:
            round_no = initial_obs.read.page.round_no
            top_hud, _ = self._round_readiness(initial_obs.read, round_no)
            if top_hud is None:
                initial_obs = None
        if initial_obs is None:
            for attempt in range(2):
                self._invalidate_page_cache()
                initial_obs = self._observe_stable()
                if initial_obs is None:
                    return None
                round_no = initial_obs.read.page.round_no
                if (
                    initial_obs.read.page.page is not PageKind.AUCTION_ROUND
                    or not 1 <= round_no <= 6
                ):
                    self._note_error("完整回合采集前页面不是可用的正常回合页")
                    return None
                top_hud, readiness_error = self._round_readiness(
                    initial_obs.read, round_no
                )
                if top_hud is not None:
                    break
                if attempt == 0:
                    self._note_error(
                        f"{readiness_error}；短暂等待后重读 HUD（不滚动网格）"
                    )
                    self._sleep(0.35)
                    initial_obs = None
                    continue
                self._save_failure_frame(initial_obs, "round-hud")
                self._note_error(readiness_error or "回合 HUD 未读全，拒绝滚动网格")
                return None
        assert initial_obs is not None and top_hud is not None
        top_read: ScreenRead = initial_obs.read
        used: InstrumentId | None = self._context.used_instrument_for(round_no)
        if used is not None:
            screen_cards: tuple[InstrumentId, ...] = round_instrument_cards(
                top_read.tokens
            )
            if used not in screen_cards:
                self._save_failure_frame(initial_obs, "round-instrument-mismatch")
                self._note_error(
                    "回合屏幕的仪器卡与本回合登记的道具不一致："
                    f"登记={used.value}，屏幕={[i.value for i in screen_cards] or '无'}；"
                    "拒绝按错误道具继续（先核对仪器列表滚动/选择）"
                )
                return None
        frames: list[Frame] | None = self._sample_grid_pages()
        if frames is None:
            return None
        try:
            grid: GridCaptureResult = merge_observed_grid(
                frames,
                system_estimate=top_hud.system_estimate,
                buff=top_hud.buff,
                round_no=round_no,
            )
        except Exception as exc:
            self._note_error(f"网格三页合并失败：{type(exc).__name__}: {exc}")
            return None
        self._save_grid_debug(
            frames,
            grid,
            initial_obs,
            tag="round-grid",
            system_estimate=top_hud.system_estimate,
            buff=top_hud.buff.value,
            round_no=round_no,
        )
        if not grid.verified or not grid.complete:
            self._save_grid_failure(
                frames,
                grid,
                initial_obs,
                tag="round-grid",
                system_estimate=top_hud.system_estimate,
                buff=top_hud.buff.value,
                round_no=round_no,
            )
            self._note_error(
                "回合网格未通过对账/完整性检查："
                f"complete={grid.complete} verified={grid.verified} "
                f"status={grid.reconciliation.status.value} "
                f"delta={grid.reconciliation.delta}；"
                + "；".join(grid.issues[:3])
            )
            return None
        try:
            observation: RoundObservation = round_observation_from_read(
                top_read,
                grid,
                assistant=(
                    self._assistant
                    if self._assistant is not AssistantRole.UNKNOWN
                    else None
                ),
                used_instrument_this_round=used,
            )
        except PerceptionAssemblyError as exc:
            self._save_failure_frame(initial_obs, "round-adapter")
            self._note_error(f"回合观测适配失败：{exc}")
            return None
        self._last_round_read = top_read
        self._last_round_no = round_no
        self._last_round_buff = top_hud.buff
        for player in observation.players:
            if player.is_myself:
                self._self_name = player.name
                break
        self._round_cache = (self._clock.monotonic(), initial_obs)
        _LOGGER.info(
            "回合 %s 完整观测：%s 件藏品，system_estimate=%s，used=%s，"
            "倒计时=%ss（回合页 OCR + 三页图像合并）",
            round_no,
            len(observation.grid),
            observation.system_estimate,
            used.value if used is not None else "无",
            top_hud.countdown_seconds,
        )
        return observation

    def read_settlement(self) -> SettlementObservation | None:
        self._invalidate_page_cache()
        initial: FrameObservation | None = self._observe_stable()
        if initial is None:
            return None
        settlement_obs: FrameObservation = initial
        read: ScreenRead = initial.read
        if read.page.page is not PageKind.AUCTION_SETTLEMENT:
            return None
        hud = read.settlement_hud
        if hud is None:
            return None
        blocking_issues: tuple[str, ...] = self._settlement_blocking_issues(hud)
        if blocking_issues:
            self._note_error(
                "结算 HUD 尚未稳定/缺少必需字段：" + "；".join(blocking_issues)
            )
            skip_receipt: InputReceipt = self._hand.skip_settlement_animation(
                self._new_attempt("skip-settlement-animation")
            )
            if skip_receipt.dispatch_status is not DispatchStatus.SENT:
                self._note_error(
                    "跳过结算动画未成功发送："
                    + (skip_receipt.error or skip_receipt.dispatch_status.value)
                )
                return None
            obs = self._observe_stable()
            if obs is None or obs.read.page.page is not PageKind.AUCTION_SETTLEMENT:
                self._note_error("跳过结算动画后未取得稳定结算页面")
                return None
            settlement_obs = obs
            read = obs.read
            hud = read.settlement_hud
            blocking_issues = (
                self._settlement_blocking_issues(hud) if hud is not None else ("缺少结算 HUD",)
            )
            if hud is None or blocking_issues:
                detail = "；".join(blocking_issues) if blocking_issues else "缺少结算 HUD"
                self._save_failure_frame(obs, "settlement-hud")
                self._note_error(f"跳过结算动画后结算 HUD 仍不完整：{detail}")
                return None
        if (
            self._last_round_no < 1
            or self._self_name is None
            or self._last_round_buff is None
        ):
            self._note_error("缺少上一回合的本人昵称/回合号/场地条件，不能构造结算真值")
            return None
        expected_round: int = self._last_round_no
        frames: list[Frame] | None = self._sample_grid_pages()
        if frames is None:
            return None
        top_hud = settlement_obs.read.settlement_hud
        if top_hud is None:
            self._note_error("结算观测缺少结算 HUD")
            return None
        try:
            grid: GridCaptureResult = merge_observed_grid(
                frames,
                system_estimate=top_hud.system_estimate,
                buff=self._last_round_buff,
                round_no=expected_round,
            )
        except Exception as exc:
            self._note_error(f"结算网格三页合并失败：{type(exc).__name__}: {exc}")
            return None
        self._save_grid_debug(
            frames,
            grid,
            settlement_obs,
            tag="settlement-grid",
            system_estimate=top_hud.system_estimate,
            buff=self._last_round_buff.value,
            round_no=expected_round,
        )
        if not grid.verified or not grid.complete:
            self._save_grid_failure(
                frames,
                grid,
                settlement_obs,
                tag="settlement-grid",
                system_estimate=top_hud.system_estimate,
                buff=self._last_round_buff.value,
                round_no=expected_round,
            )
            self._note_error(
                "结算真值网格未通过完整/对账检查："
                f"complete={grid.complete} verified={grid.verified} "
                f"status={grid.reconciliation.status.value} "
                f"delta={grid.reconciliation.delta}；"
                + "；".join(grid.issues[:4])
            )
            return None
        try:
            observation: SettlementObservation = settlement_observation_from_read(
                read,
                grid,
                self_name=self._self_name,
                require_verified_grid=True,
                expected_round=expected_round,
            )
        except PerceptionAssemblyError as exc:
            self._save_failure_frame(settlement_obs, "settlement-adapter")
            self._note_error(f"结算观测适配失败：{exc}")
            return None
        _LOGGER.info(
            "结算观测通过：result=%s winner=%s deal=%s actual=%s items=%s",
            observation.result.value,
            observation.winner_name,
            observation.deal_price,
            observation.actual_value,
            len(observation.final_grid),
        )
        return observation

    def read_report(self) -> ReportObservation | None:
        obs: FrameObservation | None = self._observe_stable()
        if obs is None or obs.read.page.page is not PageKind.REPORT:
            return None
        if self._last_round_read is None:
            self._note_error("举报页缺少上一回合 HUD 读数，不能映射昵称")
            return None
        try:
            return report_observation_from_read(obs.read, self._last_round_read)
        except PerceptionAssemblyError as exc:
            self._note_error(f"举报观测适配失败：{exc}")
            return None

    def read_bid_amount(self) -> BidAmountObservation | None:
        self._invalidate_page_cache()
        probe = getattr(self._observer, "probe_bid_amount", None)
        if callable(probe):
            self._frame_seq += 1
            try:
                fast_bid: BidAmountObservation | None = probe(
                    frame_id=self._frame_seq, batch_id=self._next_batch()
                )
            except Exception as exc:
                self._note_error(f"快速金额回读异常：{type(exc).__name__}: {exc}")
                fast_bid = None
            if fast_bid is not None:
                return fast_bid
        obs: FrameObservation | None = self._observe_stable()
        if obs is None:
            detail = self._observer.last_error or self._last_error or "未取得稳定画面"
            self._note_error(f"金额回读未取得稳定观察：{detail}")
            _LOGGER.warning("金额回读未取得稳定观察：%s", detail)
            return None
        try:
            result: BidAmountObservation | None = bid_amount_observation_from_read(
                obs.read, obs.frame.quality
            )
        except PerceptionAssemblyError as exc:
            self._note_error(f"金额回读适配失败：{exc}")
            return None
        if result is None:
            hud = obs.read.bid_amount_hud
            detail = (
                f"page={obs.read.page.page.value}, round={obs.read.page.round_no}, "
                f"overlay={obs.read.round_hud.overlay.value if obs.read.round_hud is not None else '-'}, "
                f"bid_hud={'None' if hud is None else f'round={hud.round_no},amount={hud.amount},read_ok={hud.read_ok},empty={hud.empty}'}"
            )
            self._note_error("金额回读未通过：" + detail)
            _LOGGER.warning(
                "金额回读诊断：%s；issues=%s", detail, list(obs.read.issues)
            )
            self._save_failure_frame(obs, "bid-amount")
        return result

    # ------------------------------------------------------------------ 网格采集
    def _sample_grid_pages(self) -> list[Frame] | None:
        """按用户口径完成一次网格三连采样。

        顺序固定为：快速预滚（中→底→顶，先播完首见动画）→ 顶页采样 →
        中页采样 → 底页采样 → 点顶部收尾；随后才做拼接/识别。预滚和收尾
        都是滚动条输入，不抓图；三页抓屏只对网格 10×10 区域做稳定比较。
        """
        self._invalidate_page_cache()
        self._begin_grid_batch()
        flush_receipt: InputReceipt
        try:
            flush_receipt = self._hand.flush_grid_scrollbar(
                self._new_attempt("grid-flush")
            )
        except Exception as exc:
            self._note_error(
                f"网格预滚异常：{type(exc).__name__}: {exc}"
            )
            return None
        if flush_receipt.dispatch_status is not DispatchStatus.SENT:
            self._note_error(
                "网格预滚未成功发送："
                + (flush_receipt.error or flush_receipt.dispatch_status.value)
            )
            return None
        frames: list[Frame] = []
        for target in (
            GridScrollTarget.TOP,
            GridScrollTarget.MIDDLE,
            GridScrollTarget.BOTTOM,
        ):
            frame: Frame | None = self._scroll_and_capture(target)
            if frame is None:
                return None
            frames.append(frame)
        self._invalidate_page_cache()
        top_receipt: InputReceipt
        try:
            top_receipt = self._hand.scroll_grid(
                self._new_attempt("grid-return-top"), GridScrollTarget.TOP
            )
        except Exception as exc:
            self._note_error(
                f"网格采样后回顶异常：{type(exc).__name__}: {exc}"
            )
            return None
        if top_receipt.dispatch_status is not DispatchStatus.SENT:
            self._note_error(
                "网格采样后回顶未成功发送："
                + (top_receipt.error or top_receipt.dispatch_status.value)
            )
            return None
        return frames

    def _scroll_and_capture(self, target: GridScrollTarget) -> Frame | None:
        """滚动到目标页并做一次无 OCR 的稳定抓屏；逐页 HUD 由初始完整观察代表。"""
        self._invalidate_page_cache()
        receipt: InputReceipt
        try:
            receipt = self._hand.scroll_grid(
                self._new_attempt(f"grid-{target.value}"), target
            )
        except Exception as exc:
            self._note_error(f"网格滚动 {target.value} 异常：{type(exc).__name__}: {exc}")
            return None
        if receipt.dispatch_status is not DispatchStatus.SENT:
            self._note_error(
                f"网格滚动 {target.value} 未成功发送："
                + (receipt.error or receipt.dispatch_status.value)
            )
            return None
        frame: Frame | None = self._capture_after_scroll()
        if frame is None:
            self._save_grid_stability_failure(target)
            detail: str | None = self._observer.last_error
            self._note_error(
                f"网格滚动 {target.value} 后未取得可信稳定截图"
                + (f"：{detail}" if detail else "")
            )
        return frame

    def _save_grid_stability_failure(self, target: GridScrollTarget) -> None:
        """保存最近一次网格 ROI 不稳定对帧与指标（仅 data/logs/failures，供复盘）。"""
        directory = self._failure_capture_dir
        if directory is None:
            return
        pair = getattr(self._observer, "last_grid_pair", None)
        if not isinstance(pair, tuple) or len(pair) != 2:
            return
        first_image, second_image = pair
        if not isinstance(first_image, Image.Image) or not isinstance(
            second_image, Image.Image
        ):
            return
        try:
            directory.mkdir(parents=True, exist_ok=True)
            token: str = (
                _SAFE_TOKEN_RE.sub("_", self._attempt_prefix).strip("._") or "run"
            )
            stamp: str = (
                f"{token[:80]}-grid-{target.value.removeprefix('grid_')}-unstable"
            )
            first_image.save(directory / f"{stamp}-a.png")
            second_image.save(directory / f"{stamp}-b.png")
            assessment = getattr(self._observer, "last_grid_assessment", None)
            if isinstance(assessment, _GridStabilityAssessment):
                payload: dict[str, object] = {
                    "target": target.value,
                    "mean_abs_diff": assessment.mean_abs_diff,
                    "best_shift": (
                        list(assessment.best_shift)
                        if assessment.best_shift is not None
                        else None
                    ),
                    "best_shift_mean_abs_diff": assessment.best_shift_mean_abs_diff,
                    "edge_energy_fraction": assessment.edge_energy_fraction,
                    "outside_edge_mad": assessment.outside_edge_mad,
                    "tolerated_shimmer": assessment.tolerated_shimmer,
                }
                (directory / f"{stamp}.json").write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            _LOGGER.warning("已保存网格不稳定诊断：%s", directory / stamp)
        except Exception:
            _LOGGER.exception("保存网格不稳定诊断失败（不影响运行）")

    def _capture_after_scroll(self) -> Frame | None:
        batch_id: int = self._active_batch
        for attempt in range(_SCROLL_ATTEMPTS):
            self._frame_seq += 1
            try:
                frame: Frame | None = self._observer.capture_stable(
                    frame_id=self._frame_seq,
                    batch_id=batch_id,
                    roi=GRID_VIEW_BOX,
                )
            except Exception as exc:
                self._note_error(f"网格稳定抓屏异常：{type(exc).__name__}: {exc}")
                _LOGGER.exception("网格稳定抓屏异常")
                return None
            if frame is not None and frame.quality.is_trustworthy:
                return frame
            if attempt + 1 < _SCROLL_ATTEMPTS:
                self._sleep(_STABILITY_SLEEP_SECONDS)
        return None

    # ------------------------------------------------------------------ 观察缓存
    def _cached_round_observation(self) -> FrameObservation | None:
        cached = self._round_cache
        if cached is None:
            return None
        timestamp, obs = cached
        if self._clock.monotonic() - timestamp > _CACHE_TTL_SECONDS:
            self._round_cache = None
            return None
        read = obs.read
        if (
            read.page.page is not PageKind.AUCTION_ROUND
            or not obs.frame.quality.is_trustworthy
            or self._round_readiness(read, read.page.round_no)[0] is None
        ):
            self._round_cache = None
            return None
        return obs

    def _cached_quick_page(self) -> PageObservation | None:
        cached = self._quick_page_cache
        if cached is None:
            return None
        timestamp, page = cached
        if (
            self._clock.monotonic() - timestamp > _CACHE_TTL_SECONDS
            or not page.is_trustworthy
        ):
            self._quick_page_cache = None
            return None
        return page

    def _cached_round_page(self) -> PageObservation | None:
        obs = self._cached_round_observation()
        if obs is None:
            return None
        try:
            return page_observation_from_read(obs.read, obs.frame.quality)
        except Exception:
            return None

    def _invalidate_page_cache(self) -> None:
        self._round_cache = None
        self._quick_page_cache = None

    def _save_failure_frame(self, obs: FrameObservation, tag: str) -> None:
        """失败时把 1920×1080 客户区帧存到 data/logs/failures（仅本地诊断，不含桌面）。"""
        directory = self._failure_capture_dir
        if directory is None:
            return
        try:
            directory.mkdir(parents=True, exist_ok=True)
            token = _SAFE_TOKEN_RE.sub("_", self._attempt_prefix).strip("._") or "run"
            target = directory / f"{token[:80]}-f{obs.frame.frame_id:05d}-{tag}.png"
            obs.frame.image.save(target)
        except Exception:
            _LOGGER.exception("保存失败诊断帧失败（不影响运行）")

    def _save_grid_failure(
        self,
        frames: list[Frame],
        grid: GridCaptureResult,
        base_obs: FrameObservation,
        *,
        tag: str,
        system_estimate: int,
        buff: str,
        round_no: int,
    ) -> None:
        """网格失败时保存三页原图 + 识别条目/对账明细，供根因定位（本地 data/logs）。"""
        directory = self._failure_capture_dir
        if directory is None:
            return
        try:
            directory.mkdir(parents=True, exist_ok=True)
            token = _SAFE_TOKEN_RE.sub("_", self._attempt_prefix).strip("._") or "run"
            stamp = f"{token[:80]}-{tag}-r{round_no}"
            for index, frame in enumerate(frames, start=1):
                frame.image.save(directory / f"{stamp}-p{index}.png")
            self._save_failure_frame(base_obs, tag)
            recon = grid.reconciliation
            payload: dict[str, object] = {
                "tag": tag,
                "round_no": round_no,
                "system_estimate": system_estimate,
                "buff": buff,
                "complete": grid.complete,
                "verified": grid.verified,
                "issues": list(grid.issues),
                "reconciliation": {
                    "status": recon.status.value,
                    "system_estimate": recon.system_estimate,
                    "lower_bound": recon.lower_bound,
                    "delta": recon.delta,
                    "detail": recon.detail,
                    "known_value": recon.known_value,
                    "unknown_value": recon.unknown_value,
                    "counted_items": recon.counted_items,
                    "uncounted_items": recon.uncounted_items,
                    "uncounted_reasons": list(recon.uncounted_reasons),
                },
                "items": [grid_item_debug_dict(item) for item in grid.items],
            }
            (directory / f"{stamp}.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            _LOGGER.warning(
                "已保存网格失败诊断：%s；uncounted=%s；items=%s；issues=%s",
                stamp,
                recon.uncounted_reasons,
                len(grid.items),
                grid.issues,
            )
        except Exception:
            _LOGGER.exception("保存网格失败诊断失败（不影响运行）")

    def _save_grid_debug(
        self,
        frames: list[Frame],
        grid: GridCaptureResult,
        base_obs: FrameObservation,
        *,
        tag: str,
        system_estimate: int,
        buff: str,
        round_no: int,
    ) -> None:
        """debug 模式下保存纯网格采样图、拼接图与识别元数据。

        只保留网格区域：单页是 10 列×10 行可视窗；拼接图是 10 列×25 行整仓，
        不含 HUD、倒计时、情报面板或画布黑边，便于用户直接检查行位置。
        ``items`` 的 ``row/col`` 是 0 基锚点：有轮廓时为占位左上角，1×1 彩格为
        彩格所在格（``anchor`` 字段区分；``shape`` 仍在彩格上为 ``None``）。
        任何保存失败只记日志，不影响识别/出价。
        """
        directory = self._grid_debug_dir
        if directory is None:
            return
        try:
            token: str = (
                _SAFE_TOKEN_RE.sub("_", self._attempt_prefix).strip("._") or "run"
            )
            timestamp: str = self._clock.utc_now().strftime("%Y%m%d-%H%M%S")
            stamp: str = f"{token[:80]}-{tag}-r{round_no}-{timestamp}"
            target_dir: Path = directory / stamp
            suffix: int = 1
            while target_dir.exists():
                suffix += 1
                target_dir = directory / f"{stamp}-{suffix}"
            target_dir.mkdir(parents=True, exist_ok=True)
            sample_box: tuple[int, int, int, int] = GRID_VIEW_BOX
            stitched_box: tuple[int, int, int, int] = GRID_STITCHED_BOX
            for index, (frame, page) in enumerate(
                zip(frames, grid.pages, strict=True), start=1
            ):
                crop: Image.Image = frame.image.crop(sample_box)
                crop.save(target_dir / f"{index:02d}_{page.role.value}_grid.png")
            stitched: Image.Image = grid.canvas.crop(stitched_box)
            stitched.save(target_dir / "stitched.png")
            recon = grid.reconciliation
            payload: dict[str, object] = {
                "tag": tag,
                "round_no": round_no,
                "base_frame_id": base_obs.frame.frame_id,
                "frame_ids": [frame.frame_id for frame in frames],
                "batch_id": self._active_batch,
                "sample_box": list(sample_box),
                "stitched_box": list(stitched_box),
                "sample_size": [stitched.width, stitched.height],
                "system_estimate": system_estimate,
                "buff": buff,
                "complete": grid.complete,
                "verified": grid.verified,
                "issues": list(grid.issues),
                "reconciliation": {
                    "status": recon.status.value,
                    "system_estimate": recon.system_estimate,
                    "lower_bound": recon.lower_bound,
                    "delta": recon.delta,
                    "detail": recon.detail,
                    "known_value": recon.known_value,
                    "unknown_value": recon.unknown_value,
                    "counted_items": recon.counted_items,
                    "uncounted_items": recon.uncounted_items,
                    "uncounted_reasons": list(recon.uncounted_reasons),
                },
                "pages": [
                    {
                        "index": page.page_index,
                        "role": page.role.value,
                        "sampled_rows": list(page.sampled_rows),
                        "frame_id": page.frame_id,
                    }
                    for page in grid.pages
                ],
                "items": [grid_item_debug_dict(item) for item in grid.items],
            }
            (target_dir / "meta.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            _LOGGER.info(
                "调试模式：已保存网格采样与拼接图 %s（%sx%s，rows=%s）",
                target_dir,
                stitched.width,
                stitched.height,
                [list(page.sampled_rows) for page in grid.pages],
            )
        except Exception:
            _LOGGER.exception("保存网格调试图失败（不影响运行）")

    def _settlement_blocking_issues(
        self, hud: SettlementHudObservation
    ) -> tuple[str, ...]:
        return tuple(
            issue
            for issue in hud.issues
            if any(issue.startswith(prefix) for prefix in _SETTLEMENT_REQUIRED_FIELD_PREFIXES)
        )

    def _round_readiness(
        self, read: ScreenRead, expected_round: int
    ) -> tuple[RoundHudObservation | None, str | None]:
        """滚动三页前的零成本闸门：HUD 必须已完整/可信，否则不浪费三页采样。"""
        if (
            read.page.page is not PageKind.AUCTION_ROUND
            or not 1 <= expected_round <= 6
        ):
            return None, "完整回合采集前页面不是可用的正常回合页"
        hud = self._round_hud_valid(read, expected_round)
        if hud is None:
            raw = read.round_hud
            if raw is None:
                return None, "回合 HUD 尚未稳定：缺少 round_hud"
            reasons: list[str] = []
            if read.page.round_no != expected_round or raw.round_no != expected_round:
                reasons.append(
                    f"回合号不一致(page={read.page.round_no},hud={raw.round_no})"
                )
            if raw.overlay is not RoundOverlay.NONE:
                reasons.append(f"存在弹层 {raw.overlay.value}")
            if raw.display_mode is not RoundDisplayMode.NORMAL:
                reasons.append(f"display_mode={raw.display_mode.value}")
            if not raw.history_complete:
                history_issues = [i for i in read.issues if i.startswith("history[")]
                reasons.append(
                    "history_complete=False"
                    + (f"（{history_issues[0]}）" if history_issues else "")
                )
            if raw.buff is None:
                reasons.append("buff 未读到")
            if raw.venue is None:
                reasons.append("venue 未读到")
            return None, "回合 HUD 尚未稳定：" + ("；".join(reasons) or "未知原因")
        if hud.buff is None:
            return None, "回合 HUD 尚未稳定：buff 未读到"
        blocking: list[str] = [
            issue
            for issue in read.issues
            if not issue.startswith("assistant:")
        ]
        if blocking:
            return None, "回合 HUD 尚未读全：" + "；".join(blocking[:4])
        if hud.system_estimate <= 0:
            return None, "当前估价尚未读出（system_estimate=0），不先滚动网格"
        return hud, None

    def _round_hud_valid(
        self, read: ScreenRead, expected_round: int
    ) -> RoundHudObservation | None:
        hud = read.round_hud
        if (
            read.page.page is not PageKind.AUCTION_ROUND
            or read.page.round_no != expected_round
            or hud is None
            or hud.round_no != expected_round
        ):
            return None
        if hud.overlay is not RoundOverlay.NONE:
            return None
        if hud.display_mode is not RoundDisplayMode.NORMAL or not hud.history_complete:
            return None
        if hud.buff is None or hud.venue is None:
            return None
        return hud

    # ------------------------------------------------------------------ 内部观察
    def _observe_once(self, *, batch_id: int | None = None) -> FrameObservation | None:
        resolved_batch: int = self._next_batch() if batch_id is None else batch_id
        self._frame_seq += 1
        try:
            obs: FrameObservation | None = self._observer.observe(
                frame_id=self._frame_seq, batch_id=resolved_batch
            )
        except Exception as exc:
            self._note_error(f"屏幕观察异常：{type(exc).__name__}: {exc}")
            _LOGGER.exception("屏幕观察异常")
            return None
        if obs is None:
            err: str | None = self._observer.last_error
            if err:
                self._note_error(err)
            return None
        return obs

    def _observe_stable(self, *, attempts: int = _STABLE_ATTEMPTS) -> FrameObservation | None:
        batch_id: int = self._next_batch()
        for attempt in range(attempts):
            obs: FrameObservation | None = self._observe_once(batch_id=batch_id)
            if obs is not None and obs.frame.quality.is_trustworthy:
                return obs
            if attempt + 1 < attempts:
                self._sleep(_STABILITY_SLEEP_SECONDS)
        return None

    def _learn_from_read(self, read: ScreenRead) -> None:
        hud: SetupHudObservation | None = read.setup_hud
        if (
            hud is not None
            and read.page.page is PageKind.AUCTION_HOME
            and hud.overlay is HomeOverlay.NONE
            and hud.assistant is not AssistantRole.UNKNOWN
        ):
            self._assistant = hud.assistant

    def _next_batch(self) -> int:
        self._batch_seq += 1
        return self._batch_seq

    def _new_attempt(self, tag: str) -> str:
        self._attempt_seq += 1
        return f"{self._attempt_prefix}-a{self._attempt_seq:04d}-{tag}"

    def _sleep(self, seconds: float) -> None:
        self._clock.sleep(seconds)

    def _note_error(self, message: str) -> None:
        self._last_error = message
        _LOGGER.warning("真实眼睛拒绝/失败：%s", message)

    def _begin_grid_batch(self) -> int:
        self._active_batch = self._next_batch()
        return self._active_batch


__all__: list[str] = [
    "GameEye",
    "InspectionHand",
    "LiveScreenObserver",
    "ScreenObserver",
]
