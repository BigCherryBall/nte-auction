"""新神经中枢自己的手部业务固定动作层。

边界（强约束）：

- 复用纯工具层 ``GuardedInput``/窗口守卫/布局常量；固定动作编排与回执聚合在
  ``new_app`` 内独立实现，不导入、不修改旧 ``GameHand``/旧神经中枢/旧 ``app``；
- 只实现**非页面跳转类业务固定动作**：金额清空/输入/提交出价、仪器组列表滚动/
  预览、局内仪器列表选择使用、网格滚动/预滚、跳过结算动画；
- 打开/关闭仪器栏、补全/购买/使用决定后的页面切换、举报、退出确认、离开结算
  等页面跳转统一使用 ``navigation`` 的静态 ``ActionSpec``，不进入本模块；
- 复用共享只读回执类型 ``domain.InputReceipt``/``DispatchStatus``/``ActionKind``；
  本层只返回回执，不写动作账本（账本由阶段 3.3 新引擎在发送不可逆动作前统一
  落盘，使用独立的 ``new_app`` 账本）；
- 停止语义：固定动作开始前检查一次停止请求；一旦开始按完整步骤原子执行完，
  不在步骤间插停止点；停止请求在后续等待/观测阶段生效。
"""

from __future__ import annotations

from collections.abc import Iterable

from nte_auction.agent.input import GuardedInput, Win32InputDriver
from nte_auction.agent.layout import (
    DEFAULT_CALIBRATION,
    CalibrationProfile,
    DesignPoint,
    GridScrollTarget,
    UiTarget,
)
from nte_auction.agent.window import (
    GuardCheck,
    WindowGuard,
    Win32WindowBackend,
)
from nte_auction.domain.actions import InputReceipt
from nte_auction.domain.enums import (
    ActionKind,
    DispatchStatus,
    InstrumentGroup,
    InstrumentId,
)

from .actions import FixedActionRun
from .clock import SystemClock
from .ports import MonotonicClockPort, StopPort

_PAUSE_GROUP_SCROLL: float = 0.35
_PAUSE_GROUP_PREVIEW: float = 0.4
_PAUSE_INSTRUMENT_SCROLL_BOTTOM: float = 0.7
_PAUSE_INSTRUMENT_SCROLL_TOP: float = 0.45
_PAUSE_INSTRUMENT_ROW: float = 0.4
_PAUSE_INSTRUMENT_USE: float = 0.7
_PAUSE_BID_CLEAR: float = 0.5
_PAUSE_BID_DIGIT: float = 0.13
_PAUSE_BID_AFTER_DIGITS: float = 0.35
_PAUSE_BID_SUBMIT: float = 0.5
_PAUSE_GRID_TOP_OR_BOTTOM: float = 0.7
_PAUSE_GRID_TOP_FOR_MIDDLE: float = 0.55
_PAUSE_GRID_MIDDLE_TRACK: float = 0.75
_PAUSE_GRID_FLUSH_MID_BOTTOM: float = 0.12
_PAUSE_GRID_FLUSH_TOP: float = 0.24
_PAUSE_SETTLEMENT_SKIP: float = 1.2


class BusinessHand:
    """新中枢的固定业务动作手；不读屏、不等待结果、不自动重试、不写账本。

    生产环境可直接无参构造（Windows 下建立 ``WindowGuard``/``Win32InputDriver``）；
    也可注入已构造的 ``GuardedInput``（用于组合/临时验证）。使用前可通过
    ``bind_window()`` 绑定窗口；否则第一次动作由 ``GuardedInput`` 自行检查/定位。
    """

    _guarded: GuardedInput
    _calibration: CalibrationProfile
    _clock: MonotonicClockPort
    _stop: StopPort | None
    _instrument_group: InstrumentGroup | None

    def __init__(
        self,
        *,
        guarded: GuardedInput | None = None,
        calibration: CalibrationProfile | None = None,
        clock: MonotonicClockPort | None = None,
        stop: StopPort | None = None,
        instrument_group: InstrumentGroup | None = None,
    ) -> None:
        if calibration is not None and not isinstance(calibration, CalibrationProfile):
            raise ValueError("calibration 必须是 CalibrationProfile 或 None")
        if clock is not None and not isinstance(clock, MonotonicClockPort):
            raise TypeError("clock 必须是 MonotonicClockPort 或 None")
        if stop is not None and not isinstance(stop, StopPort):
            raise TypeError("stop 必须是 StopPort 或 None")
        if instrument_group is not None and not isinstance(
            instrument_group, InstrumentGroup
        ):
            raise ValueError("instrument_group 必须是 InstrumentGroup 或 None")

        resolved_calibration: CalibrationProfile
        resolved_clock: MonotonicClockPort
        resolved_guarded: GuardedInput
        if guarded is not None:
            if not isinstance(guarded, GuardedInput):
                raise ValueError("guarded 必须是 GuardedInput 或 None")
            resolved_calibration = (
                calibration if calibration is not None else guarded.calibration
            )
            if guarded.calibration != resolved_calibration:
                raise ValueError("guarded 输入的标定配置必须与 BusinessHand 一致")
            resolved_clock = clock if clock is not None else guarded.clock
            resolved_guarded = guarded
        else:
            resolved_calibration = (
                calibration if calibration is not None else DEFAULT_CALIBRATION
            )
            resolved_clock = clock if clock is not None else SystemClock()
            effective_guard: WindowGuard = WindowGuard(
                Win32WindowBackend(), calibration=resolved_calibration
            )
            effective_driver: Win32InputDriver = Win32InputDriver()
            resolved_guarded = GuardedInput(
                effective_guard,
                effective_driver,
                calibration=resolved_calibration,
                clock=resolved_clock,
            )
        self._guarded = resolved_guarded
        self._calibration = resolved_calibration
        self._clock = resolved_clock
        self._stop = stop
        self._instrument_group = instrument_group

    # ── 只读上下文/绑定 ────────────────────────────────────────────────────
    @property
    def calibration(self) -> CalibrationProfile:
        return self._calibration

    @property
    def guard(self) -> WindowGuard:
        return self._guarded.guard

    @property
    def guarded_input(self) -> GuardedInput:
        return self._guarded

    @property
    def instrument_group(self) -> InstrumentGroup | None:
        return self._instrument_group

    def bind_window(self) -> GuardCheck:
        """自动定位并绑定当前游戏窗口（只读）；不发送输入、不激活窗口。"""
        return self._guarded.guard.bind()

    def bind_window_handle(self, handle: int) -> GuardCheck:
        """显式绑定指定 HWND（只读）；不发送输入、不激活窗口。"""
        if not isinstance(handle, int) or isinstance(handle, bool) or handle <= 0:
            raise ValueError(f"handle 必须是正整数：{handle!r}")
        return self._guarded.guard.bind(handle)

    def set_instrument_group(self, group: InstrumentGroup) -> None:
        """显式设置当前已核对的仪器组（供局内仪器行定位校验）。"""
        if not isinstance(group, InstrumentGroup):
            raise ValueError("group 必须是 InstrumentGroup")
        self._instrument_group = group

    # ── 准备页：仪器组列表滚动/预览（页面跳转走 navigation） ────────────────
    def scroll_instrument_group_list(
        self, attempt_id: str, notches: int
    ) -> InputReceipt:
        """在已打开的仪器组弹层左侧列表滚动（+ 到顶 / - 到底，最多 80 格）。"""
        target: str = f"group_list:{notches}"
        if (
            not isinstance(notches, int)
            or isinstance(notches, bool)
            or notches == 0
            or abs(notches) > 80
        ):
            return self._refused(
                attempt_id,
                ActionKind.SCROLL_INSTRUMENT_PANEL,
                target,
                0,
                "notches 必须是 -80..-1 或 1..80 的非零整数",
            )
        stopped: InputReceipt | None = self._stop_receipt(
            attempt_id, ActionKind.SCROLL_INSTRUMENT_PANEL, target, 0
        )
        if stopped is not None:
            return stopped
        run: FixedActionRun = self._begin(
            attempt_id, ActionKind.SCROLL_INSTRUMENT_PANEL, target, 0
        )
        run.scroll(
            self._calibration.target(
                UiTarget.HOME_INSTRUMENT_GROUP_LIST_SCROLL_AREA
            ),
            notches,
        )
        run.pause(_PAUSE_GROUP_SCROLL)
        return run.finish()

    def preview_instrument_group(
        self, attempt_id: str, group: InstrumentGroup
    ) -> InputReceipt:
        """点击当前列表中目标仪器组卡片，仅预览（不点底部使用/购买/补全）。"""
        if not isinstance(group, InstrumentGroup):
            return self._refused(
                attempt_id,
                ActionKind.PREVIEW_INSTRUMENT_GROUP,
                "invalid_instrument_group",
                0,
                f"group 必须是 InstrumentGroup：{group!r}",
            )
        target: str = group.value
        stopped: InputReceipt | None = self._stop_receipt(
            attempt_id, ActionKind.PREVIEW_INSTRUMENT_GROUP, target, 0
        )
        if stopped is not None:
            return stopped
        run: FixedActionRun = self._begin(
            attempt_id, ActionKind.PREVIEW_INSTRUMENT_GROUP, target, 0
        )
        run.click(self._calibration.group_row_point(group))
        run.pause(_PAUSE_GROUP_PREVIEW)
        return run.finish()

    # ── 回合内：局内仪器列表选择/使用 ──────────────────────────────────────
    def use_instrument_in_open_list(
        self,
        attempt_id: str,
        instrument_id: InstrumentId,
        *,
        round_no: int,
        used_instruments: Iterable[InstrumentId] = (),
    ) -> InputReceipt:
        """局内仪器列表已打开时：定位目标行并点击「使用」。

        打开仪器列表属于页面跳转，由 ``navigation`` 的静态边完成；本动作只负责
        列表内滚动/行点击/使用按钮。``used_instruments`` 是此前回合已使用过的
        仪器，用于按剩余列表换算当前行号。
        """
        if not isinstance(instrument_id, InstrumentId):
            return self._refused(
                attempt_id,
                ActionKind.USE_INSTRUMENT,
                "invalid_instrument",
                0,
                f"instrument_id 必须是 InstrumentId：{instrument_id!r}",
            )
        target: str = instrument_id.value
        round_refusal: InputReceipt | None = self._round_refusal(
            attempt_id, ActionKind.USE_INSTRUMENT, target, round_no, minimum=1
        )
        if round_refusal is not None:
            return round_refusal
        if self._instrument_group is None:
            return self._refused(
                attempt_id,
                ActionKind.USE_INSTRUMENT,
                target,
                round_no,
                "未配置当前仪器组，不能按位置点击局内仪器行",
            )
        if instrument_id not in self._instrument_group.instruments:
            return self._refused(
                attempt_id,
                ActionKind.USE_INSTRUMENT,
                target,
                round_no,
                f"{instrument_id.value} 不属于当前配置的 "
                f"{self._instrument_group.value}，拒绝盲点",
            )
        used: frozenset[InstrumentId] = frozenset(used_instruments)
        row_point: DesignPoint
        requires_scroll: bool
        uses_scrollbar: bool
        try:
            row_point = self._calibration.round_instrument_point(
                self._instrument_group,
                instrument_id,
                used_instruments=used,
            )
            requires_scroll = self._calibration.round_instrument_requires_scroll(
                self._instrument_group,
                instrument_id,
                used_instruments=used,
            )
            uses_scrollbar = self._calibration.round_instrument_uses_scrollbar(
                self._instrument_group,
                used_instruments=used,
            )
        except ValueError as exc:
            return self._refused(
                attempt_id,
                ActionKind.USE_INSTRUMENT,
                target,
                round_no,
                f"无法按当前剩余仪器列表定位可点击行：{exc}",
            )
        stopped: InputReceipt | None = self._stop_receipt(
            attempt_id, ActionKind.USE_INSTRUMENT, target, round_no
        )
        if stopped is not None:
            return stopped

        run: FixedActionRun = self._begin(
            attempt_id, ActionKind.USE_INSTRUMENT, target, round_no
        )
        if requires_scroll:
            run.click(
                self._calibration.target(
                    UiTarget.ROUND_INSTRUMENT_LIST_SCROLL_BOTTOM
                )
            )
            run.pause(_PAUSE_INSTRUMENT_SCROLL_BOTTOM)
        elif uses_scrollbar:
            run.click(
                self._calibration.target(
                    UiTarget.ROUND_INSTRUMENT_LIST_SCROLL_TOP
                )
            )
            run.pause(_PAUSE_INSTRUMENT_SCROLL_TOP)
        run.click(row_point)
        run.pause(_PAUSE_INSTRUMENT_ROW)
        run.click(self._calibration.target(UiTarget.INSTRUMENT_USE_BUTTON))
        run.pause(_PAUSE_INSTRUMENT_USE)
        return run.finish()

    # ── 出价：清空/输入/提交（打开出价层走 navigation；提交后等待走 navigation） ──
    def clear_bid_amount(self, attempt_id: str, *, round_no: int) -> InputReceipt:
        """出价输入层已打开时点击「清空」。"""
        target: str = "bid_amount"
        round_refusal: InputReceipt | None = self._round_refusal(
            attempt_id, ActionKind.CLEAR_BID_AMOUNT, target, round_no, minimum=1
        )
        if round_refusal is not None:
            return round_refusal
        stopped: InputReceipt | None = self._stop_receipt(
            attempt_id, ActionKind.CLEAR_BID_AMOUNT, target, round_no
        )
        if stopped is not None:
            return stopped
        run: FixedActionRun = self._begin(
            attempt_id, ActionKind.CLEAR_BID_AMOUNT, target, round_no
        )
        run.click(self._calibration.target(UiTarget.BID_CLEAR_BUTTON))
        run.pause(_PAUSE_BID_CLEAR)
        return run.finish()

    def enter_bid_amount(
        self, attempt_id: str, amount: int, *, round_no: int
    ) -> InputReceipt:
        """在已打开的出价输入层按固定数字键盘输入金额。"""
        target: str = (
            str(amount)
            if isinstance(amount, int) and not isinstance(amount, bool)
            else "invalid_amount"
        )
        if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
            return self._refused(
                attempt_id,
                ActionKind.ENTER_BID_AMOUNT,
                target,
                0,
                f"出价金额必须是正整数：{amount!r}",
            )
        digits: str = str(amount)
        if len(digits) > self._calibration.max_bid_digits:
            return self._refused(
                attempt_id,
                ActionKind.ENTER_BID_AMOUNT,
                target,
                0,
                f"金额位数 {len(digits)} 超过当前标定的输入位数上限 "
                f"{self._calibration.max_bid_digits}",
            )
        round_refusal: InputReceipt | None = self._round_refusal(
            attempt_id, ActionKind.ENTER_BID_AMOUNT, target, round_no, minimum=1
        )
        if round_refusal is not None:
            return round_refusal
        stopped: InputReceipt | None = self._stop_receipt(
            attempt_id, ActionKind.ENTER_BID_AMOUNT, target, round_no
        )
        if stopped is not None:
            return stopped
        run: FixedActionRun = self._begin(
            attempt_id, ActionKind.ENTER_BID_AMOUNT, target, round_no
        )
        for digit in digits:
            run.click(self._calibration.digit_point(digit))
            run.pause(_PAUSE_BID_DIGIT)
        run.pause(_PAUSE_BID_AFTER_DIGITS)
        return run.finish()

    def submit_bid(
        self, attempt_id: str, amount: int, *, round_no: int
    ) -> InputReceipt:
        """点击一次「确认出价」；``amount`` 仅用于回执诊断，不判断面板状态。"""
        target: str = (
            str(amount)
            if isinstance(amount, int) and not isinstance(amount, bool)
            else "invalid_amount"
        )
        if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
            return self._refused(
                attempt_id,
                ActionKind.SUBMIT_BID,
                target,
                0,
                f"出价金额必须是正整数：{amount!r}",
            )
        round_refusal: InputReceipt | None = self._round_refusal(
            attempt_id, ActionKind.SUBMIT_BID, target, round_no, minimum=1
        )
        if round_refusal is not None:
            return round_refusal
        stopped: InputReceipt | None = self._stop_receipt(
            attempt_id, ActionKind.SUBMIT_BID, target, round_no
        )
        if stopped is not None:
            return stopped
        run: FixedActionRun = self._begin(
            attempt_id, ActionKind.SUBMIT_BID, target, round_no
        )
        run.click(self._calibration.target(UiTarget.BID_CONFIRM_BUTTON))
        run.pause(_PAUSE_BID_SUBMIT)
        return run.finish()

    # ── 网格采样 ───────────────────────────────────────────────────────────
    def scroll_grid(
        self,
        attempt_id: str,
        target: GridScrollTarget,
        *,
        round_no: int,
    ) -> InputReceipt:
        """把回合页网格滚动条点击定位到顶/中/底三页（不用滚轮）。"""
        target_text: str = (
            target.value if isinstance(target, GridScrollTarget) else "invalid_grid_scroll_target"
        )
        if not isinstance(target, GridScrollTarget):
            return self._refused(
                attempt_id,
                ActionKind.SCROLL_GRID,
                target_text,
                0,
                f"target 必须是 GridScrollTarget：{target!r}",
            )
        round_refusal: InputReceipt | None = self._round_refusal(
            attempt_id, ActionKind.SCROLL_GRID, target_text, round_no, minimum=1
        )
        if round_refusal is not None:
            return round_refusal
        stopped: InputReceipt | None = self._stop_receipt(
            attempt_id, ActionKind.SCROLL_GRID, target_text, round_no
        )
        if stopped is not None:
            return stopped
        run: FixedActionRun = self._begin(
            attempt_id, ActionKind.SCROLL_GRID, target_text, round_no
        )
        if target is GridScrollTarget.TOP:
            run.click(self._calibration.target(UiTarget.GRID_SCROLL_TOP_ARROW))
            run.pause(_PAUSE_GRID_TOP_OR_BOTTOM)
        elif target is GridScrollTarget.BOTTOM:
            run.click(self._calibration.target(UiTarget.GRID_SCROLL_BOTTOM_ARROW))
            run.pause(_PAUSE_GRID_TOP_OR_BOTTOM)
        else:
            run.click(self._calibration.target(UiTarget.GRID_SCROLL_TOP_ARROW))
            run.pause(_PAUSE_GRID_TOP_FOR_MIDDLE)
            run.click(self._calibration.target(UiTarget.GRID_SCROLL_MIDDLE_TRACK))
            run.pause(_PAUSE_GRID_MIDDLE_TRACK)
        return run.finish()

    def flush_grid_scrollbar(
        self, attempt_id: str, *, round_no: int
    ) -> InputReceipt:
        """网格开拍前快速预滚（中→底→顶）消掉首见藏品动画；不抓图。"""
        target_text: str = "grid_flush"
        round_refusal: InputReceipt | None = self._round_refusal(
            attempt_id, ActionKind.SCROLL_GRID, target_text, round_no, minimum=1
        )
        if round_refusal is not None:
            return round_refusal
        stopped: InputReceipt | None = self._stop_receipt(
            attempt_id, ActionKind.SCROLL_GRID, target_text, round_no
        )
        if stopped is not None:
            return stopped
        run: FixedActionRun = self._begin(
            attempt_id, ActionKind.SCROLL_GRID, target_text, round_no
        )
        run.click(self._calibration.target(UiTarget.GRID_SCROLL_MIDDLE_TRACK))
        run.pause(_PAUSE_GRID_FLUSH_MID_BOTTOM)
        run.click(self._calibration.target(UiTarget.GRID_SCROLL_BOTTOM_ARROW))
        run.pause(_PAUSE_GRID_FLUSH_MID_BOTTOM)
        run.click(self._calibration.target(UiTarget.GRID_SCROLL_TOP_ARROW))
        run.pause(_PAUSE_GRID_FLUSH_TOP)
        return run.finish()

    # ── 结算：仅跳过动画（离开结算页面走 navigation） ───────────────────────
    def skip_settlement_animation(
        self, attempt_id: str, *, round_no: int = 0
    ) -> InputReceipt:
        """结算页只点击「跳过动画」以尽快露出最终 HUD/网格，不点退出。"""
        target_text: str = "settlement_skip"
        round_refusal: InputReceipt | None = self._round_refusal(
            attempt_id,
            ActionKind.SKIP_SETTLEMENT_ANIMATION,
            target_text,
            round_no,
            minimum=0,
        )
        if round_refusal is not None:
            return round_refusal
        stopped: InputReceipt | None = self._stop_receipt(
            attempt_id,
            ActionKind.SKIP_SETTLEMENT_ANIMATION,
            target_text,
            round_no,
        )
        if stopped is not None:
            return stopped
        run: FixedActionRun = self._begin(
            attempt_id,
            ActionKind.SKIP_SETTLEMENT_ANIMATION,
            target_text,
            round_no,
        )
        run.click(self._calibration.target(UiTarget.SETTLEMENT_SKIP_BUTTON))
        run.pause(_PAUSE_SETTLEMENT_SKIP)
        return run.finish()

    # ── 内部辅助 ───────────────────────────────────────────────────────────
    def _begin(
        self,
        attempt_id: str,
        action: ActionKind,
        target: str,
        round_no: int,
    ) -> FixedActionRun:
        return FixedActionRun(
            self._guarded,
            attempt_id=attempt_id,
            action=action,
            target=target,
            round_no=round_no,
            clock=self._clock,
        )

    def _refused(
        self,
        attempt_id: str,
        action: ActionKind,
        target: str,
        round_no: int,
        error: str,
    ) -> InputReceipt:
        if not isinstance(attempt_id, str) or not attempt_id:
            raise ValueError("attempt_id 必须是非空 str")
        return InputReceipt(
            attempt_id=attempt_id,
            action=action,
            target=target,
            round_no=round_no,
            dispatch_status=DispatchStatus.NOT_SENT,
            sent_at=0.0,
            error=error,
        )

    def _round_refusal(
        self,
        attempt_id: str,
        action: ActionKind,
        target: str,
        round_no: int,
        *,
        minimum: int,
    ) -> InputReceipt | None:
        if (
            not isinstance(round_no, int)
            or isinstance(round_no, bool)
            or not minimum <= round_no <= 6
        ):
            return self._refused(
                attempt_id,
                action,
                target,
                0,
                f"round_no 必须在 {minimum}..6：{round_no!r}",
            )
        return None

    def _stop_receipt(
        self,
        attempt_id: str,
        action: ActionKind,
        target: str,
        round_no: int,
    ) -> InputReceipt | None:
        if self._stop is None:
            return None
        try:
            requested: bool = bool(self._stop.is_requested())
        except Exception as exc:
            return self._refused(
                attempt_id,
                action,
                target,
                round_no,
                f"停止检查异常，未发送输入：{type(exc).__name__}: {exc}",
            )
        if not requested:
            return None
        return self._refused(
            attempt_id,
            action,
            target,
            round_no,
            "用户已请求停止，固定动作未发送",
        )


__all__: list[str] = ["BusinessHand"]
