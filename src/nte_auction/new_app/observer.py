"""新神经中枢自己的只读业务观察层。

职责：

- 通过 ``LiveBusinessCapture`` 做只读单帧抓屏（新中枢不做双帧稳定门；只保留
  窗口/前台/客户区守卫，不发送任何输入）；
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

from nte_auction.adapter.perception import report_observation_from_read
from nte_auction.common.log import get_logger
from nte_auction.domain.enums import InstrumentId, PageKind, Venue
from nte_auction.domain.observations import BidAmountObservation, ReportObservation
from nte_auction.models.bidding import AssistantRole
from nte_auction.models.contracts import FieldBuff
from nte_auction.perception.capture import (
    CaptureOutcome,
    CurrentWindowCheck,
    capture_client,
)
from nte_auction.perception.frame import Frame, FrameQuality
from nte_auction.perception.grid import GridCaptureResult
from nte_auction.perception.hud import (
    ASSETS_REGION,
    SETUP_ASSETS_REGIONS,
    SETUP_ASSISTANT_REGION,
    ReportHudObservation,
    ScreenRead,
    SettlementHudObservation,
    read_settlement_hud as _read_settlement_hud_rec,
)
from nte_auction.perception.observations import RoundHudObservation
from nte_auction.perception.observe import merge_observed_grid
from nte_auction.perception.ocr import OcrReader, OcrRegion, RapidOcrReader
from nte_auction.perception.page import PageMatch, find_current_venue
from nte_auction.perception.parsing import AmountParseError, parse_assets_text
from nte_auction.perception.quick_probe import (
    HOME_ASSETS_QUICK_REGION,
    HOME_VENUE_QUICK_REGION,
    SETTLEMENT_TITLE_QUICK_REGION,
    quick_bid_amount,
    quick_home_texts,
    quick_panel_preview_rows,
    quick_panel_texts,
)
from nte_auction.perception.textutil import compact_text
from nte_auction.perception.window import LocatedWindow, find_game_window

from .grid_diagnostics import GridDiagnostics
from .legacy_fullscreen import LegacyFullScreenReader
from .ports import BusinessCapturePort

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
    """一次拍卖主页局部读取结果（业务字段；不做全屏 OCR）。"""

    frame: Frame
    group_label: str
    placeholder_visible: bool
    start_button_visible: bool
    venue: Venue | None
    assistant: AssistantRole | None
    assets: int | None
    issues: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.frame, Frame):
            raise ValueError("HomeReading.frame 必须是 Frame")
        if not isinstance(self.group_label, str):
            raise ValueError("HomeReading.group_label 必须是 str")
        for name, value in (
            ("placeholder_visible", self.placeholder_visible),
            ("start_button_visible", self.start_button_visible),
        ):
            if not isinstance(value, bool):
                raise ValueError(f"HomeReading.{name} 必须是 bool")
        if self.venue is not None and not isinstance(self.venue, Venue):
            raise ValueError("HomeReading.venue 必须是 Venue 或 None")
        if self.assistant is not None and not isinstance(
            self.assistant, AssistantRole
        ):
            raise ValueError("HomeReading.assistant 必须是 AssistantRole 或 None")
        if self.assets is not None and (
            not isinstance(self.assets, int)
            or isinstance(self.assets, bool)
            or self.assets < 0
        ):
            raise ValueError("HomeReading.assets 必须是 >= 0 的 int 或 None")
        if not isinstance(self.issues, tuple) or any(
            not isinstance(issue, str) or not issue for issue in self.issues
        ):
            raise ValueError("HomeReading.issues 必须是非空 str tuple")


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
    """一次结算页局部 HUD 读取结果；不含全屏 ``ScreenRead``。"""

    frame: Frame
    hud: SettlementHudObservation

    def __post_init__(self) -> None:
        if not isinstance(self.frame, Frame):
            raise ValueError("SettlementHudReading.frame 必须是 Frame")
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
    """新中枢自己的只读单帧抓屏实现。

    每次逻辑抓屏只抓一帧，不连抓两帧比较稳定度；仍逐帧重新过窗口身份/
    前台/DPI/客户区与抓屏前后窗口守卫。单帧通过守卫后把共享契约的
    ``stable`` 标记为已接受，供 ``is_trustworthy`` 下游使用；它不再表示
    “两帧画面相同”。任何定位/抓屏异常都转成 ``CaptureOutcome.failure``。
    """

    _frame_seq: int
    _batch_seq: int

    def __init__(self) -> None:
        self._frame_seq = 0
        self._batch_seq = 0

    def begin_batch(self) -> int:
        self._batch_seq += 1
        return self._batch_seq

    def capture(self) -> CaptureOutcome:
        """抓取一帧；不比较两帧、不检查稳定度。"""
        return self._capture_single(self.begin_batch())

    def capture_in_batch(self, batch_id: int) -> CaptureOutcome:
        """在指定批次内抓取一帧；不比较两帧、不检查稳定度。"""
        if not isinstance(batch_id, int) or isinstance(batch_id, bool) or batch_id < 1:
            return CaptureOutcome.failure(f"batch_id 必须是正整数：{batch_id!r}")
        return self._capture_single(batch_id)

    def _capture_single(self, batch_id: int) -> CaptureOutcome:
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
            outcome: CaptureOutcome = capture_client(
                window,
                frame_id=frame_id,
                batch_id=batch_id,
                require_foreground=True,
                validate_current=CurrentWindowCheck.ALWAYS,
            )
            if not outcome.ok or outcome.frame is None:
                return CaptureOutcome.failure(
                    outcome.error or "单帧抓屏失败", window=outcome.window or window
                )
            frame: Frame = outcome.frame
            quality: FrameQuality = frame.quality
            if not quality.window_ok or not quality.foreground:
                return CaptureOutcome.failure(
                    "单帧抓屏窗口/前台校验未通过："
                    f"window_ok={quality.window_ok}, foreground={quality.foreground}",
                    window=outcome.window or window,
                )
            # 新中枢已取消双帧稳定门：通过窗口/前台/客户区与抓屏前后复核的
            # 单帧即视为已接受；共享 FrameQuality.is_trustworthy 仍要求
            # stable=True，因此在此显式设置，不再做像素比较。
            accepted: Frame = replace(
                frame, quality=replace(quality, stable=True, notes=())
            )
            return CaptureOutcome.success(accepted, window=outcome.window or window)
        except Exception as exc:
            return CaptureOutcome.failure(
                f"单帧抓屏异常：{type(exc).__name__}: {exc}",
                window=window,
            )


class BusinessObserver:
    """新中枢只读业务观察适配器。

    所有业务读取都先抓单帧（不做双帧稳定门），再调用 ``perception``/纯适配器；失败返回
    ``None`` 并在 ``last_error`` 给出中文原因，不抛到工作线程顶层、不伪造观测。
    本类不判断页面跳转边、不发送输入、不写账本。

    当前主页/仪器面板/出价金额/结算均为局部 ROI rec-only；回合 HUD 与举报 HUD
    在 P0-1b 前暂由私有 legacy 全屏读取器承接，禁止新增调用。
    """

    _capture: BusinessCapturePort
    _ocr: OcrReader
    _legacy_full: LegacyFullScreenReader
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
        self._legacy_full = LegacyFullScreenReader(ocr=resolved_ocr)
        self._last_error = None
        self._diagnostics = diagnostics

    @property
    def last_error(self) -> str | None:
        """最近一次业务读取失败/拒绝的中文原因。"""
        return self._last_error

    def begin_batch(self) -> int:
        """为网格三页等跨帧组合分配新批次号。"""
        return self._capture.begin_batch()

    def capture_frame(self) -> Frame | None:
        """抓取一帧业务画面（单帧，不做稳定比较）；失败返回 ``None`` 并记录原因。"""
        outcome: CaptureOutcome
        try:
            outcome = self._capture.capture()
        except Exception as exc:
            self._last_error = f"单帧抓屏异常：{type(exc).__name__}: {exc}"
            return None
        return self._trusted_frame(outcome)

    def capture_grid_frame(self, batch_id: int) -> Frame | None:
        """在同一批次内抓取一帧网格页画面（单帧）；失败返回 ``None``。"""
        outcome: CaptureOutcome
        try:
            outcome = self._capture.capture_in_batch(batch_id)
        except Exception as exc:
            self._last_error = f"单帧抓屏异常：{type(exc).__name__}: {exc}"
            return None
        return self._trusted_frame(outcome)

    def read_quick_text(self, region: OcrRegion) -> str | None:
        """抓一帧并读取单个固定区域文本（规范化后返回，失败 None）。"""
        if not isinstance(region, OcrRegion):
            raise TypeError("region 必须是 OcrRegion")
        frame: Frame | None = self.capture_frame()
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
    def read_home(self, *, read_role: bool = True) -> HomeReading | None:
        """局部读取拍卖主页业务字段。

        ``read_role=False`` 时跳过角色区域 OCR（连续对局只需资产/场地/仪器栏）；
        页面身份由导航已确认。
        """
        if not isinstance(read_role, bool):
            raise TypeError("read_role 必须是 bool")
        frame: Frame | None = self.capture_frame()
        if frame is None:
            return None
        issues: list[str] = []
        try:
            group_text: str
            start_text: str
            placeholder: bool
            group_text, start_text, placeholder = quick_home_texts(
                frame.image, self._ocr
            )
            venue_text: str = compact_text(
                self._ocr.read_region(frame.image, HOME_VENUE_QUICK_REGION)
            )
            assistant_text: str = ""
            if read_role:
                assistant_text = compact_text(
                    self._ocr.read_region(frame.image, SETUP_ASSISTANT_REGION)
                )
        except Exception as exc:
            self._last_error = f"主页局部区域 OCR 异常：{type(exc).__name__}: {exc}"
            return None

        venue: Venue | None = find_current_venue(venue_text)
        if venue is None:
            matches: list[Venue] = [
                candidate for candidate in Venue if candidate.value in venue_text
            ]
            if len(matches) == 1:
                venue = matches[0]
        if venue is None:
            issues.append(f"venue: 未读到当前会场（原文={venue_text!r}）")
        assistant: AssistantRole | None = None
        if read_role:
            assistant = _find_assistant_role(assistant_text)
            if assistant is AssistantRole.UNKNOWN:
                issues.append(f"assistant: 未读到角色（原文={assistant_text!r}）")
        assets: int | None = self._read_home_assets(frame.image, issues)
        self._last_error = None
        return HomeReading(
            frame=frame,
            group_label=group_text,
            placeholder_visible=placeholder,
            start_button_visible="开始匹配" in start_text,
            venue=venue,
            assistant=assistant,
            assets=assets,
            issues=tuple(issues),
        )

    def _read_home_assets(
        self, image: Image.Image, issues: list[str]
    ) -> int | None:
        """局部读取主页「我的资产」；读不到返回 None（不回退全屏 OCR）。"""
        last_error: str = "区域为空"
        for region in (ASSETS_REGION, HOME_ASSETS_QUICK_REGION, *SETUP_ASSETS_REGIONS):
            try:
                text: str = compact_text(self._ocr.read_region(image, region))
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                continue
            if not text:
                continue
            try:
                return parse_assets_text(text)
            except AmountParseError as exc:
                last_error = str(exc)
                continue
        issues.append(f"assets: 未读到（{last_error}）")
        return None

    def read_panel_quick(self) -> QuickPanelReading | None:
        """只抓单帧画面并读面板标题/底部按钮/前 5 行预览（不做全图 OCR）。"""
        frame: Frame | None = self.capture_frame()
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

    # ── 回合/结算/举报/出价 ────────────────────────────────────────────────
    def read_round_hud(self) -> RoundHudReading | None:
        """P0-1a 临时 legacy：完整读取当前回合页 HUD（P0-1b 删除）。"""
        frame: Frame | None = self.capture_frame()
        if frame is None:
            return None
        try:
            read: ScreenRead = self._legacy_full.read_screen(frame.image)
        except Exception as exc:
            self._last_error = f"屏幕解释异常：{type(exc).__name__}: {exc}"
            return None
        hud: RoundHudObservation | None = read.round_hud
        if read.page.page is not PageKind.AUCTION_ROUND or hud is None:
            self._last_error = self._not_page_error("回合页", read.page)
            return None
        self._last_error = None
        return RoundHudReading(
            frame=frame,
            read=read,
            hud=hud,
        )

    def read_settlement_hud(self) -> SettlementHudReading | None:
        """局部读取当前结算页 HUD（rec-only；不执行跳过/离开动作）。"""
        frame: Frame | None = self.capture_frame()
        if frame is None:
            return None
        try:
            title: str = compact_text(
                self._ocr.read_region(frame.image, SETTLEMENT_TITLE_QUICK_REGION)
            )
        except Exception as exc:
            self._last_error = f"结算页标题区域 OCR 异常：{type(exc).__name__}: {exc}"
            return None
        if "竞拍结束" not in title:
            self._last_error = f"当前不是可读取的结算页：标题={title!r}"
            return None
        try:
            hud: SettlementHudObservation = _read_settlement_hud_rec(
                frame.image, (), self._ocr
            )
        except Exception as exc:
            self._last_error = f"结算 HUD 局部读取异常：{type(exc).__name__}: {exc}"
            return None
        self._last_error = None
        return SettlementHudReading(
            frame=frame,
            hud=hud,
        )

    def read_report_hud(self) -> ReportHudReading | None:
        """P0-1a 临时 legacy：完整读取当前举报界面 HUD（P0-1b 删除）。"""
        frame: Frame | None = self.capture_frame()
        if frame is None:
            return None
        try:
            read: ScreenRead = self._legacy_full.read_screen(frame.image)
        except Exception as exc:
            self._last_error = f"屏幕解释异常：{type(exc).__name__}: {exc}"
            return None
        hud: ReportHudObservation | None = read.report_hud
        if read.page.page is not PageKind.REPORT or hud is None:
            self._last_error = self._not_page_error("举报界面", read.page)
            return None
        self._last_error = None
        return ReportHudReading(
            frame=frame,
            read=read,
            hud=hud,
        )

    def read_report(self, round_read: ScreenRead) -> ReportObservation | None:
        """P0-1a 临时 legacy：读取举报界面并映射为领域观测（P0-1b 删除）。"""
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
        """只用局部快速区域精确回读出价输入层金额；失败返回 None 交给流程重试。"""
        frame: Frame | None = self.capture_frame()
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
        if quick_error is not None:
            self._last_error = f"快速金额回读异常：{quick_error}"
        else:
            self._last_error = "快速金额区域回读未通过（不做全屏 OCR 兜底）"
        return None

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

    @staticmethod
    def _not_page_error(expected: str, match: PageMatch) -> str:
        return (
            f"当前不是可读取的{expected}：page={match.page.value}, "
            f"round_no={match.round_no}"
        )


def _find_assistant_role(text: str) -> AssistantRole:
    compact: str = compact_text(text)
    for role in AssistantRole:
        if role is AssistantRole.UNKNOWN:
            continue
        if role.value in compact:
            return role
    return AssistantRole.UNKNOWN


__all__: list[str] = [
    "BusinessCapturePort",
    "BusinessObserver",
    "HomeReading",
    "LiveBusinessCapture",
    "PanelActionKind",
    "QuickPanelReading",
    "ReportHudReading",
    "RoundHudReading",
    "SettlementHudReading",
    "classify_panel_action_text",
]
