"""新神经中枢自己的固定动作原语序列聚合。

语义从旧手部的多步原子动作规则独立实现并放入 ``new_app``（不导入旧
``GameHand``/旧 ``ActionRun``/旧神经中枢）：

- 第一步明确未发送 → 整条 ``NOT_SENT``，停止后续步骤；
- 任一输入已发出/可能发出后失败 → ``UNCERTAIN``，绝不谎报未发送；
- 驱动/守卫失败后不自动重试，后续步骤不再执行；
- 固定动作列表开始前由手部层检查停止；一旦开始按完整步骤原子执行，不在步骤间
  插入停止点。

只依赖纯底层 ``GuardedInput`` 与共享只读回执类型 ``InputReceipt``。
"""

from __future__ import annotations

import math

from nte_auction.agent.input import GuardedInput, PrimitiveResult
from nte_auction.agent.layout import DesignPoint
from nte_auction.domain.actions import InputReceipt
from nte_auction.domain.enums import ActionKind, DispatchStatus

from .ports import MonotonicClockPort


def _finite_non_negative(value: float, name: str) -> float:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(float(value))
        or float(value) < 0.0
    ):
        raise ValueError(f"{name} 必须是非负有限数：{value!r}")
    return float(value)


class FixedActionRun:
    """一条固定业务动作的多步输入聚合器，最终产出一个 ``InputReceipt``。"""

    _guarded: GuardedInput
    _attempt_id: str
    _action: ActionKind
    _target: str
    _round_no: int
    _clock: MonotonicClockPort
    _sent_count: int
    _may_have_sent: bool
    _started_at: float
    _has_started: bool
    _failed: bool
    _status: DispatchStatus
    _error: str | None

    def __init__(
        self,
        guarded: GuardedInput,
        *,
        attempt_id: str,
        action: ActionKind,
        target: str,
        round_no: int,
        clock: MonotonicClockPort | None = None,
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
        if clock is not None and not isinstance(clock, MonotonicClockPort):
            raise TypeError("clock 必须是 MonotonicClockPort 或 None")
        self._guarded = guarded
        self._attempt_id = attempt_id
        self._action = action
        self._target = target
        self._round_no = round_no
        self._clock = clock if clock is not None else guarded.clock
        self._sent_count = 0
        self._may_have_sent = False
        self._started_at = 0.0
        self._has_started = False
        self._failed = False
        self._status = DispatchStatus.NOT_SENT
        self._error = None

    @property
    def has_sent(self) -> bool:
        """是否有至少一次原语已明确发出。"""
        return self._sent_count > 0

    @property
    def failed(self) -> bool:
        return self._failed

    def _record(self, result: PrimitiveResult, description: str) -> bool:
        if result.status is DispatchStatus.SENT:
            self._sent_count += 1
            self._may_have_sent = True
            if not self._has_started:
                self._started_at = float(result.sent_at)
                self._has_started = True
            return True
        if result.status is DispatchStatus.NOT_SENT:
            if self._sent_count == 0 and not self._may_have_sent:
                self._status = DispatchStatus.NOT_SENT
                self._error = f"{description}未发送：{result.error or '原因未知'}"
            else:
                self._status = DispatchStatus.UNCERTAIN
                if not self._has_started and result.sent_at > 0.0:
                    self._started_at = float(result.sent_at)
                    self._has_started = True
                self._error = (
                    f"部分输入已发出后，{description}未发送："
                    f"{result.error or '原因未知'}"
                )
            self._failed = True
            return False
        self._status = DispatchStatus.UNCERTAIN
        self._may_have_sent = True
        if not self._has_started:
            self._started_at = float(result.sent_at)
            self._has_started = True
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
        if delay <= 0.0:
            return
        try:
            self._clock.sleep(delay)
        except Exception as exc:
            self._failed = True
            if self._may_have_sent:
                self._status = DispatchStatus.UNCERTAIN
                self._error = (
                    f"输入已发出后的等待异常：{type(exc).__name__}: {exc}"
                )
            else:
                self._status = DispatchStatus.NOT_SENT
                self._error = (
                    f"等待异常（尚未发送输入）：{type(exc).__name__}: {exc}"
                )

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


__all__: list[str] = ["FixedActionRun"]
