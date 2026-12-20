"""P4 输入原语与守卫式动作序列。

- ``GuardedInput`` 在每次点击/滚轮/按键前重新检查窗口/焦点/尺寸；失败时绝不调用后端；
- 驱动只区分“明确未发出”（``InputDriverError.dispatched=False``）与“可能已发出”，
  不返回值承诺，也不自行重试；
- ``ActionRun`` 把一条固定动作内的多个原语合成一个 ``InputReceipt``：任何一步
  在前序输入已发出后失败，整条动作只能是 ``UNCERTAIN``，绝不谎报 ``NOT_SENT``。
"""

from __future__ import annotations

import ctypes
import math
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Protocol

from nte_auction.domain.actions import InputReceipt
from nte_auction.domain.enums import ActionKind, DispatchStatus

from .layout import (
    DEFAULT_CALIBRATION,
    CalibrationProfile,
    DesignPoint,
)
from .window import WindowGuard, design_to_screen

_IS_WINDOWS: bool = sys.platform.startswith("win")


class MonotonicClock(Protocol):
    """单调时钟；测试可注入假时钟，不 sleep 真实时间。"""

    def monotonic(self) -> float: ...

    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    """真实单调时钟。"""

    def monotonic(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class InputDriverError(RuntimeError):
    """底层输入失败；``dispatched=False`` 仅表示**确定没有发出任何输入**。"""

    dispatched: bool

    def __init__(self, message: str, *, dispatched: bool) -> None:
        super().__init__(message)
        if not isinstance(dispatched, bool):
            raise ValueError("InputDriverError.dispatched 必须是 bool")
        self.dispatched = dispatched


class InputDriver(Protocol):
    """OS 输入后端；坐标必须是已经由守卫换算好的桌面屏幕像素。"""

    def click(self, screen_x: int, screen_y: int) -> None: ...

    def scroll(self, screen_x: int, screen_y: int, notches: int) -> None: ...

    def press_key(self, virtual_key: int) -> None: ...


@dataclass(frozen=True, slots=True)
class PrimitiveResult:
    """单次输入原语的结果（不是游戏效果确认）。"""

    status: DispatchStatus
    sent_at: float = 0.0
    error: str | None = None


class Win32InputDriver:
    """Win32 鼠标/滚轮/键盘输入；调用前需要已确认与游戏进程同级权限。

    - 鼠标使用 ``SetCursorPos`` + ``mouse_event``；``SetCursorPos`` 失败（例如游戏
      以管理员权限运行而本进程不是）时明确抛 ``dispatched=False``，绝不假装发出；
    - 坐标采用 DPI 感知下的桌面物理像素；窗口位置/前台由 ``WindowGuard`` 复核；
    - 不激活窗口、不重试；调用失败之后是否继续由中枢决定。
    """

    _MOUSEEVENTF_LEFTDOWN: int = 0x0002
    _MOUSEEVENTF_LEFTUP: int = 0x0004
    _MOUSEEVENTF_WHEEL: int = 0x0800
    _WHEEL_DELTA: int = 120
    _MOVE_SETTLE_SECONDS: float = 0.09
    _CLICK_HOLD_SECONDS: float = 0.06
    _NOTCH_DELAY_SECONDS: float = 0.025
    _KEY_HOLD_SECONDS: float = 0.06

    def __init__(self) -> None:
        if not _IS_WINDOWS:
            raise RuntimeError(f"Win32InputDriver 仅支持 Windows（当前：{sys.platform}）")
        self._user32: ctypes.WinDLL = ctypes.WinDLL("user32", use_last_error=True)
        self._user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        self._user32.SetCursorPos.restype = wintypes.BOOL
        self._user32.mouse_event.argtypes = [
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_void_p,
        ]
        self._user32.mouse_event.restype = None
        self._user32.keybd_event.argtypes = [
            wintypes.BYTE,
            wintypes.BYTE,
            wintypes.DWORD,
            ctypes.c_void_p,
        ]
        self._user32.keybd_event.restype = None

    def _move_pointer(self, screen_x: int, screen_y: int) -> None:
        ctypes.set_last_error(0)
        moved: int = int(self._user32.SetCursorPos(int(screen_x), int(screen_y)))
        if not moved:
            error_code: int = ctypes.get_last_error()
            raise InputDriverError(
                f"SetCursorPos({screen_x},{screen_y}) 被 Windows 拒绝（错误 {error_code}）；"
                "游戏若以管理员权限运行，输入程序也必须以同级权限启动",
                dispatched=False,
            )
        time.sleep(self._MOVE_SETTLE_SECONDS)

    def click(self, screen_x: int, screen_y: int) -> None:
        self._move_pointer(screen_x, screen_y)
        pressed: bool = False
        try:
            self._user32.mouse_event(
                self._MOUSEEVENTF_LEFTDOWN, 0, 0, 0, None
            )
            pressed = True
            time.sleep(self._CLICK_HOLD_SECONDS)
            self._user32.mouse_event(
                self._MOUSEEVENTF_LEFTUP, 0, 0, 0, None
            )
            pressed = False
        except BaseException as exc:
            if pressed:
                try:
                    self._user32.mouse_event(
                        self._MOUSEEVENTF_LEFTUP, 0, 0, 0, None
                    )
                except Exception:
                    pass
            raise InputDriverError(
                f"mouse_event 点击异常：{type(exc).__name__}: {exc}",
                dispatched=True,
            ) from exc

    def scroll(self, screen_x: int, screen_y: int, notches: int) -> None:
        if not isinstance(notches, int) or isinstance(notches, bool) or notches == 0:
            raise ValueError(f"notches 必须是非零 int：{notches!r}")
        self._move_pointer(screen_x, screen_y)
        step: int = self._WHEEL_DELTA if notches > 0 else -self._WHEEL_DELTA
        data: int = ctypes.c_uint32(step).value
        sent_any: bool = False
        try:
            for _ in range(abs(notches)):
                # 进入 OS 调用即按“可能已发出”处理：首格异常也不能断言未发出。
                sent_any = True
                self._user32.mouse_event(self._MOUSEEVENTF_WHEEL, 0, 0, data, None)
                time.sleep(self._NOTCH_DELAY_SECONDS)
        except BaseException as exc:
            raise InputDriverError(
                f"mouse_event 滚轮异常（计划 {abs(notches)} 格，首格起按可能已发出处理）："
                f"{type(exc).__name__}: {exc}",
                dispatched=sent_any,
            ) from exc

    def press_key(self, virtual_key: int) -> None:
        if (
            not isinstance(virtual_key, int)
            or isinstance(virtual_key, bool)
            or not 0 < virtual_key <= 0xFF
        ):
            raise ValueError(f"virtual_key 必须是 1..255 的 int：{virtual_key!r}")
        pressed: bool = False
        try:
            self._user32.keybd_event(int(virtual_key), 0, 0, None)
            pressed = True
            time.sleep(self._KEY_HOLD_SECONDS)
            self._user32.keybd_event(int(virtual_key), 0, 2, None)
            pressed = False
        except BaseException as exc:
            if pressed:
                try:
                    self._user32.keybd_event(int(virtual_key), 0, 2, None)
                except Exception:
                    pass
            raise InputDriverError(
                f"keybd_event 按键异常：{type(exc).__name__}: {exc}",
                dispatched=True,
            ) from exc


def _finite_non_negative(value: float, name: str) -> float:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(float(value))
        or float(value) < 0.0
    ):
        raise ValueError(f"{name} 必须是非负有限数：{value!r}")
    return float(value)


class GuardedInput:
    """带窗口守卫的输入原语入口；每个原语只发送一次，不重试。"""

    _SCROLL_BATCH_NOTCHES: int = 5

    def __init__(
        self,
        guard: WindowGuard,
        driver: InputDriver,
        *,
        calibration: CalibrationProfile = DEFAULT_CALIBRATION,
        clock: MonotonicClock | None = None,
    ) -> None:
        if not isinstance(guard, WindowGuard):
            raise ValueError("guard 必须是 WindowGuard")
        if not isinstance(calibration, CalibrationProfile):
            raise ValueError("calibration 必须是 CalibrationProfile")
        if guard.calibration != calibration:
            raise ValueError("guarded 输入的标定配置必须与 WindowGuard 一致")
        self._guard: WindowGuard = guard
        self._driver: InputDriver = driver
        self._calibration: CalibrationProfile = calibration
        self._clock: MonotonicClock = clock if clock is not None else SystemClock()

    @property
    def guard(self) -> WindowGuard:
        return self._guard

    @property
    def calibration(self) -> CalibrationProfile:
        return self._calibration

    @property
    def clock(self) -> MonotonicClock:
        return self._clock

    def _blocked(self, error: str) -> PrimitiveResult:
        return PrimitiveResult(DispatchStatus.NOT_SENT, error=error)

    def _dispatch_error(self, exc: BaseException, started: float) -> PrimitiveResult:
        message: str = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, InputDriverError) and not exc.dispatched:
            return self._blocked(message)
        return PrimitiveResult(
            DispatchStatus.UNCERTAIN, sent_at=started, error=message
        )

    def click(self, point: DesignPoint) -> PrimitiveResult:
        if not isinstance(point, DesignPoint):
            raise ValueError("click 需要 DesignPoint")
        check = self._guard.check()
        if not check.ok or check.snapshot is None:
            return self._blocked(check.message or "窗口守卫未通过")
        try:
            target = design_to_screen(check.snapshot, point, self._calibration)
        except ValueError as exc:
            return self._blocked(str(exc))
        started: float = float(self._clock.monotonic())
        try:
            self._driver.click(target.point.x, target.point.y)
        except BaseException as exc:
            return self._dispatch_error(exc, started)
        return PrimitiveResult(DispatchStatus.SENT, sent_at=started)

    def scroll(self, point: DesignPoint, notches: int) -> PrimitiveResult:
        if not isinstance(point, DesignPoint):
            raise ValueError("scroll 需要 DesignPoint")
        if not isinstance(notches, int) or isinstance(notches, bool) or notches == 0:
            raise ValueError(f"notches 必须是非零 int：{notches!r}")
        # 长滚动按小批次发送，每批前重新过守卫：失焦时不会把余下几十格
        # 继续发给新的前台/光标下窗口。每批 ≤5 格，约 125ms。
        remaining: int = abs(notches)
        sign: int = 1 if notches > 0 else -1
        sent_any: bool = False
        started: float = 0.0
        while remaining > 0:
            batch: int = sign * min(self._SCROLL_BATCH_NOTCHES, remaining)
            check = self._guard.check()
            if not check.ok or check.snapshot is None:
                message: str = check.message or "窗口守卫未通过"
                if sent_any:
                    return PrimitiveResult(
                        DispatchStatus.UNCERTAIN,
                        sent_at=started,
                        error=f"部分输入已发出后，守卫拒绝后续滚轮批次：{message}",
                    )
                return self._blocked(message)
            try:
                target = design_to_screen(check.snapshot, point, self._calibration)
            except ValueError as exc:
                if sent_any:
                    return PrimitiveResult(
                        DispatchStatus.UNCERTAIN,
                        sent_at=started,
                        error=f"部分输入已发出后，滚轮坐标失效：{exc}",
                    )
                return self._blocked(str(exc))
            if not sent_any:
                started = float(self._clock.monotonic())
            try:
                self._driver.scroll(target.point.x, target.point.y, batch)
            except BaseException as exc:
                result: PrimitiveResult = self._dispatch_error(exc, started)
                if result.status is DispatchStatus.NOT_SENT and sent_any:
                    return PrimitiveResult(
                        DispatchStatus.UNCERTAIN,
                        sent_at=started,
                        error=result.error,
                    )
                return result
            sent_any = True
            remaining -= abs(batch)
        return PrimitiveResult(DispatchStatus.SENT, sent_at=started)

    def press_key(self, virtual_key: int) -> PrimitiveResult:
        if (
            not isinstance(virtual_key, int)
            or isinstance(virtual_key, bool)
            or not 0 < virtual_key <= 0xFF
        ):
            raise ValueError(f"virtual_key 必须是 1..255 的 int：{virtual_key!r}")
        check = self._guard.check()
        if not check.ok:
            return self._blocked(check.message or "窗口守卫未通过")
        started: float = float(self._clock.monotonic())
        try:
            self._driver.press_key(virtual_key)
        except BaseException as exc:
            return self._dispatch_error(exc, started)
        return PrimitiveResult(DispatchStatus.SENT, sent_at=started)


class ActionRun:
    """一次固定动作的多步输入；聚合为唯一 ``InputReceipt`` 并 fail-closed。

    - 第一步明确未发送 → 整条 ``NOT_SENT``，停止后续步骤；
    - 任何已发出/可能发出的输入之后失败 → ``UNCERTAIN``，绝不谎报未发送；
    - 驱动异常/守卫失败后不自动重试，后续步骤也不会执行。
    """

    def __init__(
        self,
        guarded: GuardedInput,
        *,
        attempt_id: str,
        action: ActionKind,
        target: str,
        round_no: int,
        clock: MonotonicClock | None = None,
    ) -> None:
        if not isinstance(guarded, GuardedInput):
            raise ValueError("guarded 必须是 GuardedInput")
        if not isinstance(attempt_id, str) or not attempt_id:
            raise ValueError("attempt_id 必须是非空 str")
        if not isinstance(action, ActionKind):
            raise ValueError(f"action 必须是 ActionKind：{action!r}")
        if not isinstance(target, str) or not target:
            raise ValueError("target 必须是非空 str")
        if (
            not isinstance(round_no, int)
            or isinstance(round_no, bool)
            or not 0 <= round_no <= 6
        ):
            raise ValueError(f"round_no 必须在 0..6：{round_no!r}")
        self._guarded: GuardedInput = guarded
        self._attempt_id: str = attempt_id
        self._action: ActionKind = action
        self._target: str = target
        self._round_no: int = round_no
        self._clock: MonotonicClock = clock if clock is not None else guarded.clock
        self._sent_count: int = 0
        self._may_have_sent: bool = False
        self._started_at: float = 0.0
        self._failed: bool = False
        self._status: DispatchStatus = DispatchStatus.NOT_SENT
        self._error: str | None = None

    @property
    def has_sent(self) -> bool:
        """是否有至少一次原语已明确发出。"""
        return self._sent_count > 0

    @property
    def may_have_sent(self) -> bool:
        """是否可能已有输入生效（包括状态不确定）。"""
        return self._may_have_sent

    @property
    def failed(self) -> bool:
        return self._failed

    def _record(self, result: PrimitiveResult, description: str) -> bool:
        if result.status is DispatchStatus.SENT:
            self._sent_count += 1
            self._may_have_sent = True
            if self._started_at == 0.0:
                self._started_at = float(result.sent_at)
            return True
        if result.status is DispatchStatus.NOT_SENT:
            if self._sent_count == 0 and not self._may_have_sent:
                self._status = DispatchStatus.NOT_SENT
                self._error = f"{description}未发送：{result.error or '原因未知'}"
            else:
                self._status = DispatchStatus.UNCERTAIN
                if self._started_at == 0.0 and result.sent_at > 0.0:
                    self._started_at = float(result.sent_at)
                self._error = (
                    f"部分输入已发出后，{description}未发送："
                    f"{result.error or '原因未知'}"
                )
            self._failed = True
            return False
        # UNCERTAIN
        self._status = DispatchStatus.UNCERTAIN
        self._may_have_sent = True
        if self._started_at == 0.0:
            self._started_at = float(result.sent_at)
        self._error = f"{description}发送状态不确定：{result.error or '原因未知'}"
        self._failed = True
        return False

    def click(self, point: DesignPoint) -> bool:
        if self._failed:
            return False
        return self._record(self._guarded.click(point), "点击")

    def scroll(self, point: DesignPoint, notches: int) -> bool:
        if self._failed:
            return False
        return self._record(self._guarded.scroll(point, notches), "滚轮")

    def press_key(self, virtual_key: int) -> bool:
        if self._failed:
            return False
        return self._record(self._guarded.press_key(virtual_key), "按键")

    def pause(self, seconds: float) -> None:
        if self._failed:
            return
        delay: float = _finite_non_negative(seconds, "pause.seconds")
        if delay > 0.0:
            try:
                self._clock.sleep(delay)
            except Exception as exc:
                # 时钟/等待异常也不能让多步动作抛丢回执；已发过输入按 UNCERTAIN。
                self._failed = True
                if self._may_have_sent:
                    self._status = DispatchStatus.UNCERTAIN
                    self._error = (
                        f"输入已发出后的等待异常：{type(exc).__name__}: {exc}"
                    )
                else:
                    self._status = DispatchStatus.NOT_SENT
                    self._error = f"等待异常（尚未发送输入）：{type(exc).__name__}: {exc}"

    def finish(self) -> InputReceipt:
        if not self._failed:
            if self._sent_count == 0:
                self._status = DispatchStatus.NOT_SENT
                self._error = "动作没有任何已发送的输入"
            else:
                self._status = DispatchStatus.SENT
                self._error = None
        sent_at: float = (
            0.0 if self._status is DispatchStatus.NOT_SENT else self._started_at
        )
        return InputReceipt(
            attempt_id=self._attempt_id,
            action=self._action,
            target=self._target,
            round_no=self._round_no,
            dispatch_status=self._status,
            sent_at=sent_at,
            error=self._error,
        )


__all__: list[str] = [
    "ActionRun",
    "GuardedInput",
    "InputDriver",
    "InputDriverError",
    "MonotonicClock",
    "PrimitiveResult",
    "SystemClock",
    "Win32InputDriver",
]
