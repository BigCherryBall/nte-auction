"""新神经中枢自己的只读业务观察层。

职责：

- 通过 ``LiveBusinessCapture`` 做只读稳定抓屏（单帧成对确认；不等待整帧之外的
  额外条件，不发送任何输入）；
- 通过 ``BusinessObserver`` 复用 ``perception`` 的 HUD/快速区域/网格读取能力，
  读取拍卖主页、回合 HUD、结算、举报、出价金额、仪器面板与网格三页数据；
- 页面级身份判断（当前是哪一页）由独立 ``navigation`` 静态页面网络负责，本模块
  只读取业务字段，不把业务数据写进页面节点。

边界：本模块不导入旧 ``app.live_*``/旧 ``automation``/旧 ``GameEye``，不发送
点击/按键/滚动，不写入任何记录或账本。页面跳转与输入动作分别由
``navigation`` 和 ``new_app.hand`` 负责。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import Enum

from PIL import Image

from nte_auction.adapter.perception import (
    bid_amount_observation_from_read,
    report_observation_from_read,
)
from nte_auction.common.log import get_logger
from nte_auction.domain.enums import InstrumentId, PageKind
from nte_auction.domain.observations import BidAmountObservation, ReportObservation
from nte_auction.models.contracts import FieldBuff
from nte_auction.perception.capture import (
    CaptureOutcome,
    CurrentWindowCheck,
    capture_client,
)
from nte_auction.perception.frame import Frame, FrameQuality
from nte_auction.perception.grid import GridCaptureResult
from nte_auction.perception.hud import (
    ReadOnlyInterpreter,
    ReportHudObservation,
    ScreenRead,
    SettlementHudObservation,
    SetupHudObservation,
)
from nte_auction.perception.observations import (
    BidAmountHudObservation,
    InstrumentPanelObservation,
    RoundHudObservation,
)
from nte_auction.perception.observe import FrameObservation, merge_observed_grid
from nte_auction.perception.ocr import OcrReader, OcrRegion, RapidOcrReader
from nte_auction.perception.page import HomeOverlay, PageMatch
from nte_auction.perception.quick_probe import (
    quick_bid_amount,
    quick_home_texts,
    quick_panel_preview_rows,
    quick_panel_texts,
)
from nte_auction.perception.textutil import compact_text
from nte_auction.perception.window import LocatedWindow, find_game_window

from .clock import SystemClock
from .grid_diagnostics import GridDiagnostics
from .ports import BusinessCapturePort, MonotonicClockPort
from .stability import (
    MEAN_ABS_DIFF_STABLE_THRESHOLD,
    grid_roi_is_stable,
    mean_abs_image_difference,
)

DEFAULT_STABILITY_INTERVAL_SECONDS: float = 0.15
"""两次稳定比较抓屏之间的间隔（与现有实时观察一致）。"""

_LOGGER = get_logger("new_app.observer")


class PanelActionKind(Enum):
    """仪器组弹层底部按钮的语义类别。"""

    REFILL = "refill"
    PURCHASE = "purchase"
    USE = "use"
    UNKNOWN = "unknown"


def classify_panel_action_text(text: str) -> PanelActionKind:
    """把仪器面板底部按钮文案归类；读不准返回 ``UNKNOWN``。

    只按关键语义整词判断，不按价格/位置猜按钮。该口径从旧准备编排借鉴后独立
    放入 ``new_app``，不依赖旧中枢实现。
    """
    compact: str = compact_text(text)
    if not compact:
        return PanelActionKind.UNKNOWN
    if "补全" in compact:
        return PanelActionKind.REFILL
    if "购买" in compact and "使用" in compact:
        return PanelActionKind.PURCHASE
    if "使用" in compact and "购买" not in compact:
        return PanelActionKind.USE
    return PanelActionKind.UNKNOWN


@dataclass(frozen=True, slots=True)
class HomeReading:
    """一次拍卖主页完整读取结果。"""

    frame: Frame
    read: ScreenRead
    setup: SetupHudObservation
    group_label: str
    placeholder_visible: bool
    start_button_visible: bool

    def __post_init__(self) -> None:
        if not isinstance(self.frame, Frame):
            raise ValueError("HomeReading.frame 必须是 Frame")
        if not isinstance(self.read, ScreenRead):
            raise ValueError("HomeReading.read 必须是 ScreenRead")
        if not isinstance(self.setup, SetupHudObservation):
            raise ValueError("HomeReading.setup 必须是 SetupHudObservation")
        if not isinstance(self.group_label, str):
            raise ValueError("HomeReading.group_label 必须是 str")
        for name, value in (
            ("placeholder_visible", self.placeholder_visible),
            ("start_button_visible", self.start_button_visible),
        ):
            if not isinstance(value, bool):
                raise ValueError(f"HomeReading.{name} 必须是 bool")


@dataclass(frozen=True, slots=True)
class PanelReading:
    """一次仪器组弹层完整读取结果（含底部按钮语义）。"""

    frame: Frame
    read: ScreenRead
    panel: InstrumentPanelObservation
    action_text: str
    action_kind: PanelActionKind

    def __post_init__(self) -> None:
        if not isinstance(self.frame, Frame):
            raise ValueError("PanelReading.frame 必须是 Frame")
        if not isinstance(self.read, ScreenRead):
            raise ValueError("PanelReading.read 必须是 ScreenRead")
        if not isinstance(self.panel, InstrumentPanelObservation):
            raise ValueError("PanelReading.panel 必须是 InstrumentPanelObservation")
        if not isinstance(self.action_text, str):
            raise ValueError("PanelReading.action_text 必须是 str")
        if not isinstance(self.action_kind, PanelActionKind):
            raise ValueError("PanelReading.action_kind 必须是 PanelActionKind")


@dataclass(frozen=True, slots=True)
class QuickPanelReading:
    """仪器组弹层的快速区域读取（不做全图 OCR；由流程核对标题/按钮/预览）。"""

    frame: Frame
    title: str
    action_text: str
    action_kind: PanelActionKind
    preview_rows: tuple[InstrumentId | None, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.frame, Frame):
            raise ValueError("QuickPanelReading.frame 必须是 Frame")
        if not isinstance(self.title, str):
            raise ValueError("QuickPanelReading.title 必须是 str")
        if not isinstance(self.action_text, str):
            raise ValueError("QuickPanelReading.action_text 必须是 str")
        if not isinstance(self.action_kind, PanelActionKind):
            raise ValueError("QuickPanelReading.action_kind 必须是 PanelActionKind")
        if not isinstance(self.preview_rows, tuple):
            raise ValueError("QuickPanelReading.preview_rows 必须是 tuple")
        for row in self.preview_rows:
            if row is not None and not isinstance(row, InstrumentId):
                raise ValueError(
                    f"QuickPanelReading.preview_rows 元素非法：{row!r}"
                )


@dataclass(frozen=True, slots=True)
class RoundHudReading:
    """一次回合页完整读取结果；``read`` 可供后续网格/举报适配使用。"""

    frame: Frame
    read: ScreenRead
    hud: RoundHudObservation

    def __post_init__(self) -> None:
        if not isinstance(self.frame, Frame):
            raise ValueError("RoundHudReading.frame 必须是 Frame")
        if not isinstance(self.read, ScreenRead):
            raise ValueError("RoundHudReading.read 必须是 ScreenRead")
        if not isinstance(self.hud, RoundHudObservation):
            raise ValueError("RoundHudReading.hud 必须是 RoundHudObservation")


@dataclass(frozen=True, slots=True)
class SettlementHudReading:
    """一次结算页完整读取结果；``read`` 可供后续真值网格适配使用。"""

    frame: Frame
    read: ScreenRead
    hud: SettlementHudObservation

    def __post_init__(self) -> None:
        if not isinstance(self.frame, Frame):
            raise ValueError("SettlementHudReading.frame 必须是 Frame")
        if not isinstance(self.read, ScreenRead):
            raise ValueError("SettlementHudReading.read 必须是 ScreenRead")
        if not isinstance(self.hud, SettlementHudObservation):
            raise ValueError("SettlementHudReading.hud 必须是 SettlementHudObservation")


@dataclass(frozen=True, slots=True)
class ReportHudReading:
    """一次举报界面完整读取结果。"""

    frame: Frame
    read: ScreenRead
    hud: ReportHudObservation

    def __post_init__(self) -> None:
        if not isinstance(self.frame, Frame):
            raise ValueError("ReportHudReading.frame 必须是 Frame")
        if not isinstance(self.read, ScreenRead):
            raise ValueError("ReportHudReading.read 必须是 ScreenRead")
        if not isinstance(self.hud, ReportHudObservation):
            raise ValueError("ReportHudReading.hud 必须是 ReportHudObservation")


class LiveBusinessCapture:
    """新中枢自己的只读稳定抓屏实现。

    每次逻辑抓屏连续抓两帧（同 ``frame_id``/``batch_id``），逐帧重新过窗口身份/
    前台/DPI/客户区守卫；整帧或指定 ROI 稳定性不通过时如实返回 ``stable=False``
    的画面，由观察层拒绝使用。任何定位/抓屏异常都转成 ``CaptureOutcome.failure``。
    """

    _clock: MonotonicClockPort
    _interval_seconds: float
    _max_mean_abs_diff: float
    _frame_seq: int
    _batch_seq: int

    def __init__(
        self,
        *,
        clock: MonotonicClockPort | None = None,
        stability_interval_seconds: float = DEFAULT_STABILITY_INTERVAL_SECONDS,
        max_mean_abs_diff: float = MEAN_ABS_DIFF_STABLE_THRESHOLD,
    ) -> None:
        if clock is not None and not isinstance(clock, MonotonicClockPort):
            raise TypeError("clock 必须是 MonotonicClockPort 或 None")
        if (
            not isinstance(stability_interval_seconds, (int, float))
            or isinstance(stability_interval_seconds, bool)
            or float(stability_interval_seconds) < 0.0
        ):
            raise ValueError("stability_interval_seconds 必须是非负数")
        if (
            not isinstance(max_mean_abs_diff, (int, float))
            or isinstance(max_mean_abs_diff, bool)
            or not 0.0 <= float(max_mean_abs_diff) <= 255.0
        ):
            raise ValueError("max_mean_abs_diff 必须在 0..255")
        self._clock = clock if clock is not None else SystemClock()
        self._interval_seconds = float(stability_interval_seconds)
        self._max_mean_abs_diff = float(max_mean_abs_diff)
        self._frame_seq = 0
        self._batch_seq = 0

    def begin_batch(self) -> int:
        self._batch_seq += 1
        return self._batch_seq

    def capture_stable(
        self,
        *,
        roi: tuple[int, int, int, int] | None = None,
    ) -> CaptureOutcome:
        return self._capture_pair(self.begin_batch(), roi=roi)

    def capture_stable_in_batch(
        self,
        batch_id: int,
        *,
        roi: tuple[int, int, int, int] | None = None,
    ) -> CaptureOutcome:
        if not isinstance(batch_id, int) or isinstance(batch_id, bool) or batch_id < 1:
            return CaptureOutcome.failure(f"batch_id 必须是正整数：{batch_id!r}")
        return self._capture_pair(batch_id, roi=roi)

    def _capture_pair(
        self,
        batch_id: int,
        *,
        roi: tuple[int, int, int, int] | None,
    ) -> CaptureOutcome:
        try:
            window: LocatedWindow | None = find_game_window()
        except Exception as exc:
            return CaptureOutcome.failure(
                f"查找异环游戏窗口失败：{type(exc).__name__}: {exc}"
            )
        if window is None:
            return CaptureOutcome.failure("未找到异环游戏窗口")

        self._frame_seq += 1
        frame_id: int = self._frame_seq
        try:
            first: CaptureOutcome = capture_client(
                window,
                frame_id=frame_id,
                batch_id=batch_id,
                require_foreground=True,
                validate_current=CurrentWindowCheck.ALWAYS,
            )
            if not first.ok or first.frame is None:
                return CaptureOutcome.failure(
                    first.error or "第一次抓屏失败", window=first.window or window
                )
            self._clock.sleep(self._interval_seconds)
            second: CaptureOutcome = capture_client(
                window,
                frame_id=frame_id,
                batch_id=batch_id,
                require_foreground=True,
                validate_current=CurrentWindowCheck.ALWAYS,
            )
            if not second.ok or second.frame is None:
                return CaptureOutcome.failure(
                    second.error or "第二次抓屏失败", window=second.window or window
                )

            first_image: Image.Image = first.frame.image
            second_image: Image.Image = second.frame.image
            stable: bool
            failure_note: str
            if roi is not None:
                first_crop: Image.Image = first_image.crop(roi)
                second_crop: Image.Image = second_image.crop(roi)
                stable = grid_roi_is_stable(first_crop, second_crop)
                failure_note = "" if stable else "两次抓屏网格区域不稳定"
            else:
                stable = (
                    mean_abs_image_difference(first_image, second_image)
                    <= self._max_mean_abs_diff
                )
                failure_note = "" if stable else "两次抓屏画面差异超过阈值"
            quality: FrameQuality = replace(
                second.frame.quality,
                stable=stable,
                notes=() if stable else (f"{failure_note}，stable=False",),
            )
            stable_frame: Frame = replace(second.frame, quality=quality)
            return CaptureOutcome.success(stable_frame, window=second.window)
        except Exception as exc:
            return CaptureOutcome.failure(
                f"稳定抓屏异常：{type(exc).__name__}: {exc}",
                window=window,
            )


class BusinessObserver:
    """新中枢只读业务观察适配器。

    所有业务读取都先用稳定抓屏，再调用 ``perception``/纯适配器；失败返回
    ``None`` 并在 ``last_error`` 给出中文原因，不抛到工作线程顶层、不伪造观测。
    本类不判断页面跳转边、不发送输入、不写账本。
    """

    _capture: BusinessCapturePort
    _ocr: OcrReader
    _interpreter: ReadOnlyInterpreter
    _last_error: str | None
    _diagnostics: GridDiagnostics | None

    def __init__(
        self,
        *,
        capture: BusinessCapturePort | None = None,
        ocr: OcrReader | None = None,
        diagnostics: GridDiagnostics | None = None,
    ) -> None:
        if capture is not None and not isinstance(capture, BusinessCapturePort):
            raise TypeError("capture 必须是 BusinessCapturePort 或 None")
        if ocr is not None and not isinstance(ocr, OcrReader):
            raise TypeError("ocr 必须是 OcrReader 或 None")
        if diagnostics is not None and not isinstance(diagnostics, GridDiagnostics):
            raise TypeError("diagnostics 必须是 GridDiagnostics 或 None")
        resolved_capture: BusinessCapturePort = (
            capture if capture is not None else LiveBusinessCapture()
        )
        resolved_ocr: OcrReader = ocr if ocr is not None else RapidOcrReader()
        self._capture = resolved_capture
        self._ocr = resolved_ocr
        self._interpreter = ReadOnlyInterpreter(ocr=resolved_ocr)
        self._last_error = None
        self._diagnostics = diagnostics

    @property
    def last_error(self) -> str | None:
        """最近一次业务读取失败/拒绝的中文原因。"""
        return self._last_error

    def begin_batch(self) -> int:
        """为网格三页等跨帧组合分配新批次号。"""
        return self._capture.begin_batch()

    def capture_stable_frame(
        self,
        *,
        roi: tuple[int, int, int, int] | None = None,
    ) -> Frame | None:
        """抓取一帧可信稳定画面（不含 OCR）；失败返回 ``None`` 并记录原因。"""
        outcome: CaptureOutcome
        try:
            outcome = self._capture.capture_stable(roi=roi)
        except Exception as exc:
            self._last_error = f"稳定抓屏异常：{type(exc).__name__}: {exc}"
            return None
        return self._trusted_frame(outcome)

    def capture_grid_frame(
        self,
        batch_id: int,
        *,
        roi: tuple[int, int, int, int] | None = None,
    ) -> Frame | None:
        """在同一批次内抓取一帧网格页稳定画面；失败返回 ``None``。"""
        outcome: CaptureOutcome
        try:
            outcome = self._capture.capture_stable_in_batch(batch_id, roi=roi)
        except Exception as exc:
            self._last_error = f"稳定抓屏异常：{type(exc).__name__}: {exc}"
            return None
        return self._trusted_frame(outcome)

    def read_quick_text(self, region: OcrRegion) -> str | None:
        """稳定抓一帧并读取单个固定区域文本（规范化后返回，失败 None）。"""
        if not isinstance(region, OcrRegion):
            raise TypeError("region 必须是 OcrRegion")
        frame: Frame | None = self.capture_stable_frame()
        if frame is None:
            return None
        try:
            text: str = compact_text(self._ocr.read_region(frame.image, region))
        except Exception as exc:
            self._last_error = f"快速区域 OCR 异常：{type(exc).__name__}: {exc}"
            return None
        self._last_error = None
        return text

    # ── 主页/仪器面板 ──────────────────────────────────────────────────────
    def read_home(self) -> HomeReading | None:
        """读取拍卖主页完整 HUD + 快捷区域字段。"""
        observation: FrameObservation | None = self._observe_full()
        if observation is None:
            return None
        read: ScreenRead = observation.read
        setup: SetupHudObservation | None = read.setup_hud
        if read.page.page is not PageKind.AUCTION_HOME or setup is None:
            self._last_error = self._not_page_error("拍卖主页", observation)
            return None
        try:
            group_text: str
            start_text: str
            placeholder: bool
            group_text, start_text, placeholder = quick_home_texts(
                observation.frame.image, self._ocr
            )
        except Exception as exc:
            self._last_error = f"主页快速区域 OCR 异常：{type(exc).__name__}: {exc}"
            return None
        self._last_error = None
        return HomeReading(
            frame=observation.frame,
            read=read,
            setup=setup,
            group_label=group_text,
            placeholder_visible=placeholder,
            start_button_visible="开始匹配" in start_text,
        )

    def read_panel_quick(self) -> QuickPanelReading | None:
        """只抓稳定画面并读面板标题/底部按钮/前 5 行预览（不做全图 OCR）。"""
        frame: Frame | None = self.capture_stable_frame()
        if frame is None:
            return None
        try:
            title: str
            action_text: str
            title, action_text = quick_panel_texts(frame.image, self._ocr)
            rows: tuple[InstrumentId | None, ...] = quick_panel_preview_rows(
                frame.image, self._ocr
            )
        except Exception as exc:
            self._last_error = f"仪器面板快速区域 OCR 异常：{type(exc).__name__}: {exc}"
            return None
        self._last_error = None
        return QuickPanelReading(
            frame=frame,
            title=title,
            action_text=action_text,
            action_kind=classify_panel_action_text(action_text),
            preview_rows=rows,
        )

    def read_instrument_panel(self) -> PanelReading | None:
        """完整读取拍卖主页仪器组弹层 + 底部按钮语义。"""
        observation: FrameObservation | None = self._observe_full()
        if observation is None:
            return None
        read: ScreenRead = observation.read
        setup: SetupHudObservation | None = read.setup_hud
        panel: InstrumentPanelObservation | None = (
            setup.instrument_panel if setup is not None else None
        )
        if (
            read.page.page is not PageKind.AUCTION_HOME
            or setup is None
            or setup.overlay is not HomeOverlay.INSTRUMENT_GROUP
            or panel is None
        ):
            self._last_error = self._not_page_error("仪器组弹层", observation)
            return None
        try:
            _title: str
            action_text: str
            _title, action_text = quick_panel_texts(
                observation.frame.image, self._ocr
            )
        except Exception as exc:
            self._last_error = f"仪器面板按钮区域 OCR 异常：{type(exc).__name__}: {exc}"
            return None
        self._last_error = None
        return PanelReading(
            frame=observation.frame,
            read=read,
            panel=panel,
            action_text=action_text,
            action_kind=classify_panel_action_text(action_text),
        )

    # ── 回合/结算/举报/出价 ────────────────────────────────────────────────
    def read_round_hud(self) -> RoundHudReading | None:
        """完整读取当前回合页 HUD（不滚动网格、不发送输入）。"""
        observation: FrameObservation | None = self._observe_full()
        if observation is None:
            return None
        read: ScreenRead = observation.read
        hud: RoundHudObservation | None = read.round_hud
        if read.page.page is not PageKind.AUCTION_ROUND or hud is None:
            self._last_error = self._not_page_error("回合页", observation)
            return None
        self._last_error = None
        return RoundHudReading(
            frame=observation.frame,
            read=read,
            hud=hud,
        )

    def read_settlement_hud(self) -> SettlementHudReading | None:
        """完整读取当前结算页 HUD（不执行跳过动画、不离开结算页）。"""
        observation: FrameObservation | None = self._observe_full()
        if observation is None:
            return None
        read: ScreenRead = observation.read
        hud: SettlementHudObservation | None = read.settlement_hud
        if read.page.page is not PageKind.AUCTION_SETTLEMENT or hud is None:
            self._last_error = self._not_page_error("结算页", observation)
            return None
        self._last_error = None
        return SettlementHudReading(
            frame=observation.frame,
            read=read,
            hud=hud,
        )

    def read_report_hud(self) -> ReportHudReading | None:
        """完整读取当前举报界面 HUD（不关闭页面）。"""
        observation: FrameObservation | None = self._observe_full()
        if observation is None:
            return None
        read: ScreenRead = observation.read
        hud: ReportHudObservation | None = read.report_hud
        if read.page.page is not PageKind.REPORT or hud is None:
            self._last_error = self._not_page_error("举报界面", observation)
            return None
        self._last_error = None
        return ReportHudReading(
            frame=observation.frame,
            read=read,
            hud=hud,
        )

    def read_report(self, round_read: ScreenRead) -> ReportObservation | None:
        """读取举报界面并按上一回合读取映射为领域观测。"""
        if not isinstance(round_read, ScreenRead):
            raise TypeError("round_read 必须是 ScreenRead")
        report: ReportHudReading | None = self.read_report_hud()
        if report is None:
            return None
        try:
            result: ReportObservation = report_observation_from_read(
                report.read, round_read
            )
        except Exception as exc:
            self._last_error = f"举报观测映射失败：{type(exc).__name__}: {exc}"
            return None
        self._last_error = None
        return result

    def read_bid_amount(self) -> BidAmountObservation | None:
        """快速区域优先、完整 OCR 兜底地精确回读出价输入层金额。"""
        frame: Frame | None = self.capture_stable_frame()
        if frame is None:
            return None

        quick_result: BidAmountObservation | None
        quick_error: str | None = None
        try:
            quick_result = quick_bid_amount(frame, self._ocr)
        except Exception as exc:
            quick_result = None
            quick_error = f"{type(exc).__name__}: {exc}"
        if quick_result is not None:
            self._last_error = None
            return quick_result

        read: ScreenRead | None = self._interpret_frame(frame)
        if read is None:
            if quick_error is not None:
                self._last_error = (
                    f"{self._last_error or '完整 OCR 失败'}；"
                    f"快速金额回读异常={quick_error}"
                )
            return None
        try:
            result: BidAmountObservation | None = bid_amount_observation_from_read(
                read, frame.quality
            )
        except Exception as exc:
            self._last_error = f"出价金额适配失败：{type(exc).__name__}: {exc}"
            return None
        if result is None:
            hud: BidAmountHudObservation | None = read.bid_amount_hud
            hud_detail: str
            if hud is None:
                hud_detail = "bid_amount_hud=None"
            else:
                hud_detail = (
                    f"hud_round={hud.round_no},amount={hud.amount},"
                    f"read_ok={hud.read_ok},empty={hud.empty}"
                )
            detail: str = (
                f"page={read.page.page.value}, round={read.page.round_no}, "
                f"{hud_detail}"
            )
            if quick_error is not None:
                detail += f"；快速金额回读异常={quick_error}"
            self._last_error = "金额回读未通过：" + detail
            return None
        self._last_error = None
        return result

    # ── 网格三页 ───────────────────────────────────────────────────────────
    def merge_grid(
        self,
        frames: Sequence[Frame],
        *,
        system_estimate: int,
        buff: FieldBuff | None,
        round_no: int,
        tag: str = "round-grid",
        base_frame: Frame | None = None,
    ) -> GridCaptureResult | None:
        """把同批次顶/中/底三帧合并为固定切片网格结果；失败返回 ``None``。

        对账/完整性未通过时记 ERROR；若注入了 ``GridDiagnostics``，则按其配置
        保存 debug 采样图与失败诊断（保存异常不影响返回值）。
        """
        if not isinstance(tag, str) or not tag:
            raise ValueError("tag 必须是非空 str")
        if base_frame is not None and not isinstance(base_frame, Frame):
            raise TypeError("base_frame 必须是 Frame 或 None")
        try:
            result: GridCaptureResult = merge_observed_grid(
                frames,
                system_estimate=system_estimate,
                buff=buff,
                round_no=round_no,
            )
        except Exception as exc:
            self._last_error = f"网格三页合并失败：{type(exc).__name__}: {exc}"
            _LOGGER.error(
                "网格三页合并失败（round=%d，tag=%s）：%s: %s",
                round_no,
                tag,
                type(exc).__name__,
                exc,
            )
            return None
        self._last_error = None
        recon = result.reconciliation
        if not result.verified or not result.complete:
            label: str = "结算网格" if tag == "settlement-grid" else "回合网格"
            _LOGGER.error(
                "%s对账不正确（round=%d，tag=%s）：verified=%s，complete=%s，"
                "status=%s，system_estimate=%d，lower_bound=%d，delta=%d；"
                "issues=%s；detail=%s",
                label,
                round_no,
                tag,
                result.verified,
                result.complete,
                recon.status.value,
                recon.system_estimate,
                recon.lower_bound,
                recon.delta,
                list(result.issues),
                recon.detail,
            )
        if self._diagnostics is not None:
            self._diagnostics.record_merged(
                frames,
                result,
                base_frame=base_frame,
                tag=tag,
                round_no=round_no,
                system_estimate=system_estimate,
                buff=buff.value if buff is not None else "None",
            )
        return result

    # ── 内部只读实现 ───────────────────────────────────────────────────────
    def _trusted_frame(self, outcome: CaptureOutcome) -> Frame | None:
        if not outcome.ok or outcome.frame is None:
            self._last_error = outcome.error or "抓屏未产生可用画面"
            return None
        frame: Frame = outcome.frame
        quality: FrameQuality = frame.quality
        if not quality.is_trustworthy:
            notes: str = "；".join(quality.notes) or "画面不稳定或窗口状态不可信"
            self._last_error = f"抓屏质量不可信：{notes}"
            return None
        self._last_error = None
        return frame

    def _interpret_frame(self, frame: Frame) -> ScreenRead | None:
        try:
            read: ScreenRead = self._interpreter.interpret(frame.image)
        except Exception as exc:
            self._last_error = f"屏幕解释异常：{type(exc).__name__}: {exc}"
            return None
        self._last_error = None
        return read

    def _observe_full(self) -> FrameObservation | None:
        frame: Frame | None = self.capture_stable_frame()
        if frame is None:
            return None
        read: ScreenRead | None = self._interpret_frame(frame)
        if read is None:
            return None
        return FrameObservation(frame=frame, read=read)

    @staticmethod
    def _not_page_error(expected: str, observation: FrameObservation) -> str:
        match: PageMatch = observation.read.page
        return (
            f"当前不是可读取的{expected}：page={match.page.value}, "
            f"round_no={match.round_no}"
        )


__all__: list[str] = [
    "BusinessCapturePort",
    "BusinessObserver",
    "DEFAULT_STABILITY_INTERVAL_SECONDS",
    "HomeReading",
    "LiveBusinessCapture",
    "PanelActionKind",
    "PanelReading",
    "QuickPanelReading",
    "ReportHudReading",
    "RoundHudReading",
    "SettlementHudReading",
    "classify_panel_action_text",
]
